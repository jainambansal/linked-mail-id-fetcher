import json
import os
import re
import time
from dataclasses import dataclass
from typing import List, Set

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
    pages_to_scrape: int  # used as scroll iterations for feed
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


DEFAULT_OUTPUT = "output/post_emails.txt"
FEED_URL = "https://www.linkedin.com/feed/"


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
        driver.get(FEED_URL)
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


def load_existing_emails(path: str) -> Set[str]:
    emails: Set[str] = set()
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


def scroll_to_bottom(driver: webdriver.Chrome, pause: float = 1.0) -> bool:
    try:
        last_height = driver.execute_script("return document.body.scrollHeight")
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        time.sleep(pause)
        new_height = driver.execute_script("return document.body.scrollHeight")
        return new_height > last_height
    except Exception:
        return False


def collect_feed_emails(driver: webdriver.Chrome) -> List[str]:
    emails: Set[str] = set()
    try:
        main = driver.find_element(By.CSS_SELECTOR, "main[aria-label='Main Feed']")
    except Exception:
        # Fallback to body
        main = driver.find_element(By.TAG_NAME, "body")

    # 1) mailto: links
    try:
        mailtos = main.find_elements(By.CSS_SELECTOR, "a[href^='mailto:']")
        for a in mailtos:
            href = a.get_attribute("href") or ""
            if href.lower().startswith("mailto:"):
                emails.add(href.split(":", 1)[1])
    except Exception:
        pass

    # 2) Extract from text within visible feed area
    try:
        text = main.text or ""
        for e in extract_emails_from_text(text):
            emails.add(e)
    except Exception:
        pass

    return sorted(emails)


def main():
    cfg = Config.load("config.json")
    out_path = DEFAULT_OUTPUT
    driver = build_driver(cfg)
    try:
        if not ensure_logged_in(driver, cfg):
            print("Login failed. Set headless=false and complete checks, then rerun.")
            return
        print("[posts] Logged in and session ready")
        save_session(driver, cfg.session_file)

        driver.get(FEED_URL)
        wait = WebDriverWait(driver, cfg.explicit_wait_seconds)
        wait.until(lambda d: d.execute_script("return document.readyState") == "complete")

        existing = load_existing_emails(out_path)
        total_iterations = max(1, int(cfg.pages_to_scrape))  # reuse as scroll cycles
        print(f"[posts] Starting feed scrape: {total_iterations} scroll iterations; existing emails: {len(existing)}")

        # Initial harvest
        found = collect_feed_emails(driver)
        new = [e for e in found if e not in existing]
        if new:
            append_emails(out_path, new)
            existing.update(new)
            print(f"[posts] Initial harvest: +{len(new)} emails (total {len(existing)})")

        for i in range(total_iterations):
            # Infinite scroll step
            progressed = scroll_to_bottom(driver, pause=1.2)
            # Harvest after scroll
            found = collect_feed_emails(driver)
            new = [e for e in found if e not in existing]
            if new:
                append_emails(out_path, new)
                existing.update(new)
                print(f"[posts] Scroll {i+1}/{total_iterations}: +{len(new)} (total {len(existing)})")

            # Periodically refresh the feed to load fresh posts
            if (i + 1) % 10 == 0:
                try:
                    print("[posts] Refreshing feed to load fresh posts...")
                    driver.refresh()
                    WebDriverWait(driver, cfg.explicit_wait_seconds).until(
                        lambda d: d.execute_script("return document.readyState") == "complete"
                    )
                    # small pause then a small scroll to kick lazy loaders
                    time.sleep(1.0)
                    _ = scroll_to_bottom(driver, pause=0.8)
                except Exception:
                    pass

            if not progressed:
                # No further content loaded, stop early
                print("[posts] No further content detected; stopping early.")
                break

    finally:
        try:
            save_session(driver, cfg.session_file)
        except Exception:
            pass
        driver.quit()
        print(f"[posts] Finished. Total unique emails: {len(existing)} -> {out_path}")


if __name__ == "__main__":
    main()
