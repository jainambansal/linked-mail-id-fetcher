import json
import os
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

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


def build_driver(cfg: Config) -> webdriver.Chrome:
    chrome_options = Options()
    if cfg.headless:
        chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--disable-gpu")
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--window-size=1440,900")
    chrome_options.add_argument("--lang=en-US")
    # Reduce automation fingerprints
    chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"]) 
    chrome_options.add_experimental_option("useAutomationExtension", False)

    driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=chrome_options)
    driver.set_page_load_timeout(cfg.page_load_timeout_seconds)
    if cfg.implicit_wait_seconds:
        driver.implicitly_wait(cfg.implicit_wait_seconds)

    # Stealth-ish tweaks
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": (
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
    })
    return driver


def load_session(driver: webdriver.Chrome, session_path: str):
    if not os.path.exists(session_path):
        return False
    with open(session_path, "r") as f:
        sess = json.load(f)
    try:
        driver.get("https://www.linkedin.com/")
        # set localStorage
        for k, v in sess.get("localStorage", {}).items():
            driver.execute_script("window.localStorage.setItem(arguments[0], arguments[1]);", k, v)
        # set cookies
        for cookie in sess.get("cookies", []):
            # sanitize cookie fields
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
    # dump localStorage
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
    # Try using saved session first
    used_session = load_session(driver, cfg.session_file)

    # Check if already logged in by loading feed and confirming page load + URL
    try:
        driver.get("https://www.linkedin.com/feed/")
        WebDriverWait(driver, 8).until(lambda d: d.execute_script("return document.readyState") == "complete")
        if "/feed" in (driver.current_url or ""):
            return True
    except Exception:
        pass

    # Do credential login
    driver.get(cfg.sign_in_url)
    wait = WebDriverWait(driver, cfg.explicit_wait_seconds)
    try:
        email_el = wait.until(EC.presence_of_element_located((By.ID, "username")))
        pwd_el = wait.until(EC.presence_of_element_located((By.ID, "password")))
        email_el.clear(); email_el.send_keys(cfg.email)
        pwd_el.clear(); pwd_el.send_keys(cfg.password)
        pwd_el.send_keys(Keys.ENTER)

        # Wait for redirect to logged-in page
        wait.until(
            EC.any_of(
                EC.url_contains("/feed"),
                EC.url_contains("/jobs"),
                EC.presence_of_element_located((By.CSS_SELECTOR, "a[data-test-global-nav-link='feed']")),
            )
        )
        # Save new session
        save_session(driver, cfg.session_file)
        return True
    except Exception:
        return False


def extract_emails_from_text(text: str) -> List[str]:
    found = set()
    for m in EMAIL_REGEX.finditer(text or ""):
        found.add(m.group(0))
    return list(found)


def safe_get_text(el) -> str:
    try:
        return el.text or ""
    except Exception:
        return ""


def scrape_job_detail_for_emails(driver: webdriver.Chrome) -> Dict[str, List[str]]:
    wait = WebDriverWait(driver, 15)
    emails: List[str] = []
    contact_emails: List[str] = []

    # 1) From the details wrapper
    try:
        wrapper = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div.jobs-search__job-details--wrapper")))
        emails.extend(extract_emails_from_text(safe_get_text(wrapper)))
    except Exception:
        pass

    # 2) From People you can reach out to -> profile -> contact overlay
    try:
        # Find the heading h2 with the exact text
        headings = driver.find_elements(By.CSS_SELECTOR, "div.job-details-module h2.text-heading-large")
        target_parent = None
        for h in headings:
            if "People you can reach out to" in (h.text or ""):
                # parent .job-details-module
                parent = h.find_element(By.XPATH, "ancestor::div[contains(@class, 'job-details-module')]")
                target_parent = parent
                break
        if target_parent is not None:
            # Find first profile link to /in/
            profile_links = target_parent.find_elements(By.CSS_SELECTOR, "a[href*='linkedin.com/in/']")
            first_link = None
            for a in profile_links:
                href = a.get_attribute("href") or ""
                if "linkedin.com/in/" in href:
                    first_link = href
                    break
            if first_link:
                profile_contact = first_link.rstrip("/") + "/overlay/contact-info/"
                # Open in same tab to simplify
                current = driver.current_url
                driver.get(profile_contact)
                try:
                    panel = WebDriverWait(driver, 10).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "div[aria-labelledby='pv-contact-info']"))
                    )
                    contact_emails.extend(extract_emails_from_text(safe_get_text(panel)))
                except Exception:
                    pass
                finally:
                    driver.get(current)
    except Exception:
        pass

    return {"detail_emails": sorted(set(emails)), "contact_emails": sorted(set(contact_emails))}


def collect_job_cards_links(driver: webdriver.Chrome) -> List[str]:
    links: List[str] = []
    # Job results are typically within li[data-occludable-job-id]
    items = driver.find_elements(By.CSS_SELECTOR, "li[data-occludable-job-id]")
    for li in items:
        try:
            a = li.find_element(By.CSS_SELECTOR, "a[href*='/jobs/view/']")
            href = a.get_attribute("href")
            if href:
                # Normalize to absolute
                if href.startswith("/"):
                    href = "https://www.linkedin.com" + href
                links.append(href)
        except Exception:
            continue
    # Fallback: any clickable job card links
    if not links:
        anchors = driver.find_elements(By.CSS_SELECTOR, "a.job-card-container__link")
        for a in anchors:
            href = a.get_attribute("href")
            if href and "/jobs/view/" in href:
                if href.startswith("/"):
                    href = "https://www.linkedin.com" + href
                links.append(href)
    # Deduplicate preserving order
    seen = set()
    uniq = []
    for u in links:
        if u not in seen:
            seen.add(u); uniq.append(u)
    return uniq


def paginate_next(driver: webdriver.Chrome) -> bool:
    # Click button with aria-label="View next page"
    try:
        btn = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "button[aria-label='View next page']"))
        )
        driver.execute_script("arguments[0].click();", btn)
        # wait for list to refresh: quick sleep + presence of some job card
        time.sleep(1.2)
        WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "li[data-occludable-job-id]"))
        )
        return True
    except Exception:
        return False


def append_output(path: str, text: str):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)
        if not text.endswith("\n"):
            f.write("\n")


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


def scroll_to_bottom_once(driver: webdriver.Chrome, pause: float = 1.0):
    try:
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        time.sleep(pause)
        driver.execute_script("window.scrollTo(0, 0);")
        time.sleep(0.3)
    except Exception:
        pass


def main():
    cfg = Config.load("config.json")
    driver = build_driver(cfg)
    try:
        logged = ensure_logged_in(driver, cfg)
        if not logged:
            print("Login failed. If 2FA is enabled, complete it manually, then rerun.")
            return

        # Use saved session going forward to reduce re-logins
        save_session(driver, cfg.session_file)

        driver.get(cfg.start_url)
        wait = WebDriverWait(driver, cfg.explicit_wait_seconds)
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "li[data-occludable-job-id]")))
        # Scroll to bottom once to trigger lazy loading of cards, then back to top
        scroll_to_bottom_once(driver, pause=1.0)

        for page_idx in range(cfg.pages_to_scrape):
            print(f"Scraping page {page_idx+1}/{cfg.pages_to_scrape}")
            links = collect_job_cards_links(driver)

            # Load already-saved emails to avoid duplicates across runs
            existing_emails = load_existing_emails(cfg.output_file)

            for idx, href in enumerate(links):
                try:
                    # Click job in list to load details pane if in two pane layout
                    try:
                        # Find corresponding anchor in the list by href to click (to avoid full navigation)
                        anchor = driver.find_element(By.CSS_SELECTOR, f"a[href*='{href.split('/jobs/view/')[1].split('/')[0]}']")
                        driver.execute_script("arguments[0].click();", anchor)
                        # wait details to load
                        WebDriverWait(driver, 15).until(
                            EC.presence_of_element_located((By.CSS_SELECTOR, "div.jobs-search__job-details--wrapper"))
                        )
                    except Exception:
                        # Fallback: open the job detail page directly
                        driver.get(href)

                    emails_dict = scrape_job_detail_for_emails(driver)
                    combined = sorted(set(emails_dict.get("detail_emails", []) + emails_dict.get("contact_emails", [])))
                    # Append only new emails, one per line
                    new_emails = [e for e in combined if e and e not in existing_emails]
                    if new_emails:
                        append_emails(cfg.output_file, new_emails)
                        existing_emails.update(new_emails)

                    # Go back to results page if we navigated away
                    if driver.current_url.startswith("https://www.linkedin.com/jobs/view/"):
                        driver.back()
                        try:
                            WebDriverWait(driver, 10).until(
                                EC.presence_of_element_located((By.CSS_SELECTOR, "li[data-occludable-job-id]"))
                            )
                        except Exception:
                            pass
                except Exception as e:
                    # Do not write errors to output file anymore; keep console clean
                    print(f"Error processing job: {href} -> {e}")
                    continue

            if page_idx < cfg.pages_to_scrape - 1:
                moved = paginate_next(driver)
                if not moved:
                    print("No further pages or pagination failed.")
                    break
                # After page changes, scroll to bottom once to load all cards, then back to top
                scroll_to_bottom_once(driver, pause=1.0)

    finally:
        try:
            save_session(driver, cfg.session_file)
        except Exception:
            pass
        driver.quit()


if __name__ == "__main__":
    main()
