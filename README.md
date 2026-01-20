# LinkedIn Job Email Scraper (Selenium)

## What it does
- **Logs in** to LinkedIn using credentials from `config.json`.
- **Reuses session** (cookies + localStorage) from `session.json` to avoid repeated logins.
- Opens the jobs search URL from `config.json`, iterates pages via the button with `aria-label="View next page"`.
- For each job card:
  - Loads the details panel (`div.jobs-search__job-details--wrapper`) and extracts emails from visible text.
  - Looks for the section heading `People you can reach out to` in a parent `div.job-details-module`, takes the first profile link (`/in/`), opens its `.../overlay/contact-info/` URL, and extracts emails there.
- Writes results to `output/output.txt`.

## Install
```
python3 -m venv .venv
source .venv/bin/activate  # on macOS/Linux
pip install -r requirements.txt
```

## Configure
Edit `config.json`:
- **email**: your LinkedIn email
- **password**: your LinkedIn password
- **pages_to_scrape**: how many pages to process (default 10)
- **headless**: run Chrome without UI (`true`/`false`)
- **start_url**: jobs search URL to start from
- **sign_in_url**: login page used by the script
- **session_file**: where cookies + localStorage are stored (used before login, saved after)
- **output_file**: where results are appended

Edit `process_mails/sendMail.py`:
- **SUBJECT**: Line no. 19
- **TEXT**: Line no. 20
- **ATTACHMENT**: Line no. 22 

## Run
```
python posts_scraper.py
```

