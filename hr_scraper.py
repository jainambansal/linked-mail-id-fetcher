import json
import os
import re
import time
from dataclasses import dataclass
from typing import List

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")


@dataclass
class Config:
    email: str
    password: str
    pages_to_scrape: int
    headless: bool
    start_url: str
    sign_in_url: str
    session_file: str
    output_file: str
    implicit_wait_seconds: int = 0
    page_load_timeout_seconds: int = 60
    explicit_wait_seconds: int = 25

    @staticmethod
    def load(path: str) -> "Config":
        with open(path, "r") as f:
            data = json.load(f)
        return Config(**data)


PEOPLE_SEARCH_URL = "https://www.linkedin.com/search/results/people/?keywords=hr%20&origin=SWITCH_SEARCH_VERTICAL"
DEFAULT_OUTPUT = "output/hr_emails.txt"


def build_driver(cfg: Config) -> webdriver.Chrome:
    chrome_options = Options()
    if cfg.headless:
        chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--disable-gpu")
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--window-size=1440,900")
    chrome_options.add_argument("--lang=en-US")
    chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"]) 
    chrome_options.add_experimental_option("useAutomationExtension", False)

    driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=chrome_options)
    driver.set_page_load_timeout(cfg.page_load_timeout_seconds)
    if cfg.implicit_wait_seconds:
        driver.implicitly_wait(cfg.implicit_wait_seconds)

    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": (
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
    })
    return driver


def load_session(driver: webdriver.Chrome, session_path: str) -> bool:
    if not os.path.exists(session_path):
        return False
    with open(session_path, "r") as f:
        sess = json.load(f)
    try:
        driver.get("https://www.linkedin.com/")
        for k, v in sess.get("localStorage", {}).items():
            driver.execute_script("window.localStorage.setItem(arguments[0], arguments[1]);", k, v)
        for cookie in sess.get("cookies", []):
            cookie = {k: v for k, v in cookie.items() if k in {"name", "value", "domain", "path", "expiry", "httpOnly", "secure", "sameSite"}}
            try:
                driver.add_cookie(cookie)
            except Exception:
                pass
        driver.refresh()
        return True
    except Exception:
        return False


def save_session(driver: webdriver.Chrome, session_path: str):
    sess = {"cookies": driver.get_cookies(), "localStorage": {}}
    try:
        keys = driver.execute_script("return Object.keys(window.localStorage);")
        for k in keys:
            v = driver.execute_script("return window.localStorage.getItem(arguments[0]);", k)
            sess["localStorage"][k] = v
    except Exception:
        pass
    os.makedirs(os.path.dirname(session_path) or ".", exist_ok=True)
    with open(session_path, "w") as f:
        json.dump(sess, f, indent=2)


def ensure_logged_in(driver: webdriver.Chrome, cfg: Config) -> bool:
    load_session(driver, cfg.session_file)
    try:
        driver.get("https://www.linkedin.com/feed/")
        WebDriverWait(driver, 8).until(lambda d: d.execute_script("return document.readyState") == "complete")
        if "/feed" in (driver.current_url or ""):
            return True
    except Exception:
        pass

    # Credentials login
    driver.get(cfg.sign_in_url)
    wait = WebDriverWait(driver, cfg.explicit_wait_seconds)
    try:
        email_el = wait.until(EC.presence_of_element_located((By.ID, "username")))
        pwd_el = wait.until(EC.presence_of_element_located((By.ID, "password")))
        email_el.clear(); email_el.send_keys(cfg.email)
        pwd_el.clear(); pwd_el.send_keys(cfg.password)
        pwd_el.send_keys(Keys.ENTER)
        wait.until(lambda d: "linkedin.com" in (d.current_url or ""))
        save_session(driver, cfg.session_file)
        return True
    except Exception:
        return False


def load_existing_emails(path: str) -> set:
    emails = set()
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    e = line.strip()
                    if e:
                        emails.add(e)
    except Exception:
        pass
    return emails


def append_emails(path: str, emails: List[str]):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for e in emails:
            f.write(f"{e}\n")


def extract_emails_from_text(text: str) -> List[str]:
    found = set()
    for m in EMAIL_REGEX.finditer(text or ""):
        found.add(m.group(0))
    return list(found)


def scroll_to_bottom_once(driver: webdriver.Chrome, pause: float = 1.0):
    try:
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        time.sleep(pause)
        driver.execute_script("window.scrollTo(0, 0);")
        time.sleep(0.3)
    except Exception:
        pass


def collect_profile_links_on_page(driver: webdriver.Chrome) -> List[str]:
    links: List[str] = []
    cards = driver.find_elements(By.CSS_SELECTOR, "div[data-view-name='people-search-result']")
    for card in cards:
        try:
            a = card.find_element(By.CSS_SELECTOR, "a[href*='linkedin.com/in/']")
            href = a.get_attribute("href")
            if href:
                if href.startswith("/"):
                    href = "https://www.linkedin.com" + href
                links.append(href)
        except Exception:
            continue
    # dedupe preserving order
    seen = set()
    uniq = []
    for u in links:
        if u not in seen:
            seen.add(u); uniq.append(u)
    return uniq


def extract_contact_emails(driver: webdriver.Chrome, profile_url: str) -> List[str]:
    base = profile_url.rstrip("/") + "/overlay/contact-info/"
    current = driver.current_url
    try:
        driver.get(base)
        panel = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "div[aria-labelledby='pv-contact-info']"))
        )
        text = panel.text or ""
        return extract_emails_from_text(text)
    except Exception:
        return []
    finally:
        try:
            driver.get(current)
        except Exception:
            pass


def paginate_next(driver: webdriver.Chrome) -> bool:
    def get_active_page_index() -> int:
        try:
            el = driver.find_element(By.CSS_SELECTOR, "button[data-testid^='pagination-indicator-'][aria-current='true'] span")
            txt = (el.text or "").strip()
            return int(txt)
        except Exception:
            return -1

    # Capture state before click
    before_index = get_active_page_index()
    first_card = None
    try:
        cards = driver.find_elements(By.CSS_SELECTOR, "div[data-view-name='people-search-result']")
        if cards:
            first_card = cards[0]
    except Exception:
        pass

    try:
        btn = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "button[data-testid='pagination-controls-next-button-visible']"))
        )
        # Scroll into view and click via JS to avoid intercept issues
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
        time.sleep(0.2)
        for _ in range(2):
            try:
                driver.execute_script("arguments[0].click();", btn)
                break
            except Exception:
                time.sleep(0.3)

        # Wait for either: page index change OR first card staleness OR list refresh
        try:
            WebDriverWait(driver, 15).until(
                lambda d: get_active_page_index() != before_index
            )
        except Exception:
            if first_card is not None:
                try:
                    WebDriverWait(driver, 10).until(EC.staleness_of(first_card))
                except Exception:
                    pass
            # Ensure new cards present
            try:
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, "div[data-view-name='people-search-result']"))
                )
            except Exception:
                pass

        return True
    except Exception:
        return False


def main():
    cfg = Config.load("config.json")
    out_path = DEFAULT_OUTPUT
    driver = build_driver(cfg)
    try:
        if not ensure_logged_in(driver, cfg):
            print("Login failed. Set headless=false and complete checks, then rerun.")
            return
        save_session(driver, cfg.session_file)

        target_url = PEOPLE_SEARCH_URL
        driver.get(target_url)
        wait = WebDriverWait(driver, cfg.explicit_wait_seconds)
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div[data-view-name='people-search-result']")))
        scroll_to_bottom_once(driver, pause=1.0)

        existing = load_existing_emails(out_path)

        for page_idx in range(cfg.pages_to_scrape):
            print(f"HR page {page_idx+1}/{cfg.pages_to_scrape}")
            # Ensure lazy-loaded results are present on current page
            scroll_to_bottom_once(driver, pause=0.8)
            links = collect_profile_links_on_page(driver)
            for href in links:
                try:
                    emails = extract_contact_emails(driver, href)
                    print(emails)
                    new_emails = [e for e in sorted(set(emails)) if e and e not in existing]
                    if new_emails:
                        append_emails(out_path, new_emails)
                        existing.update(new_emails)
                except Exception as e:
                    print(f"Error profile {href}: {e}")
                    continue

            if page_idx < cfg.pages_to_scrape - 1:
                moved = paginate_next(driver)
                if not moved:
                    print("No further people pages or pagination failed.")
                    break
                scroll_to_bottom_once(driver, pause=1.0)

    finally:
        try:
            save_session(driver, cfg.session_file)
        except Exception:
            pass
        driver.quit()


if __name__ == "__main__":
    main()
