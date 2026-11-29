# Weekly Livestock Production & Feed Cost Digest - Client Setup Guide

**Prepared for:** Nova Highlands Livestock Ltd (Uasin Gishu County)  
**Support:** Kimnovix Operations Automation - WhatsApp/Phone: `+254 7XX XXX XXX` - Email: `support@example.com`

## What This Tool Does

Every Monday at **7:00 AM (Kenyan time)**, this tool reads your farm's daily operations records (an **Excel workbook**, or a CSV file if you prefer), calculates exact weekly KPIs for each section (mortality %, feed kg per head per day, total KES feed cost, KES per head per day, average KES/kg, and week-on-week changes), flags threshold breaches, adds a short plain-English management summary, and emails the report to your managers.

If the AI summary service is offline, the email still goes out with all verified KPI tables.

---

## What Is in This Folder

| File | What it is |
|---|---|
| `run.bat` | Double-click launcher with a simple numbered menu |
| `config.env.example` | Settings template. `run.bat` copies it to `config.env` on the first run |
| `weekly_livestock_digest.py` | Email, settings, schedule and status program |
| `weekly_livestock_core.py` | Excel/CSV reader and KPI calculator |
| `weekly_operations_template.xlsx` | **Blank Excel workbook for the clerk** (start here) |
| `sample_weekly_operations.xlsx` | Two weeks of sample data in Excel, for the first test (the settings file starts out pointing at it) |
| `weekly_operations_template.csv` | The same blank sheet as a CSV, if you prefer CSV |
| `sample_weekly_operations.csv` | The same sample data as a CSV |
| `requirements.txt` | List of add-on packages installed automatically on the first run |
| `README.md` | This guide |

Files the tool creates later and that stay on this PC: `config.env` (your passwords), `digest.log` and `core.log` (activity logs), `digest_state.json` (which weeks were sent), `digest.lock`, `digest_preview.html` and the `venv` folder. Do not email or share `config.env`.

---

## Requirements

- Windows 10 or 11 office computer
- **Python 3.13** installed from [python.org](https://www.python.org/downloads/) (tick **"Add python.exe to PATH"** during setup)
- Microsoft Excel (any version from 2010 on), or any spreadsheet program that saves `.xlsx` files
- A Gmail sending account with **2-Step Verification** turned on and a **16-character Gmail App Password**
- An Anthropic API key (`ANTHROPIC_API_KEY`)
- Internet on the first run (to install packages) and on Monday mornings (to send)

---

## One-Time Setup (5 Minutes)

1. **Unblock and extract the folder.** Right-click the ZIP file, click **Properties**, tick **Unblock** if you see it, click **OK**, then right-click again and choose **Extract All...** to a permanent location (for example, `C:\FarmReports\`). Do not run it from inside the ZIP file.
2. **Double-click `run.bat`** inside the extracted `weekly_digest` folder. On the first run it creates `config.env` and opens it in Notepad. Fill in:
   - `DATA_PATH` - your Excel workbook (for example `D:\FarmData\farm_records.xlsx`), or the folder where the clerk saves the weekly workbooks (for example `D:\FarmData\2026`). It starts as `DATA_PATH=sample_weekly_operations.xlsx`, so you can leave it for the first test and change it to your own workbook afterwards. The sample covers the two full weeks before this package was prepared; if you test later than the week after that, pressing `2` will say "No data received" for the sample, which is expected
   - `EXCEL_SHEET` - leave blank to read the first tab of the workbook, or type the tab name (for example `Daily Records`)
   - `ANTHROPIC_API_KEY` - your Anthropic API key
   - `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` - your sending Gmail and its 16-character App Password (not your normal Gmail password)
   - `REPORT_RECIPIENTS` - manager email addresses separated by commas
   - Save and close Notepad.
3. **Double-click `run.bat` again.** With internet connected, it installs the required packages automatically (1 to 3 minutes) and opens the launcher menu.
4. **Press `1` (Check settings)** to confirm there are no typos in `config.env`, then **press `2` (Preview report offline)** to open the HTML report in your browser.
5. **Press `3` (Send weekly report now)** for a live test email, then **press `4` (Turn on Monday automatic schedule)** so Windows runs it automatically every Monday at 7:00 AM EAT.

---

## Launcher Menu

| Key | What it does | Sends email? |
|---|---|---|
| `1` | Checks every setting in `config.env` and lists what to fix | No |
| `2` | Builds last week's report and opens the preview in your browser | No |
| `3` | Builds last week's report and emails it to the managers | Yes |
| `4` | Turns on the Monday automatic schedule in Windows Task Scheduler | No |
| `5` | Shows the last week sent and the last 5 log lines | No |
| `6` | Turns off the Monday automatic schedule | No |
| `0` | Closes the menu | No |

---

## Weekly Clerk Routine (Excel)

1. Open your workbook (the first time, copy `weekly_operations_template.xlsx` to your data folder and rename it, for example `farm_records.xlsx`).
2. Type one row per section per day, Monday through Sunday. Keep these exact column names in row 1:

   `date,section,opening_head,births_live,transfers_in,transfers_out,sales_out,deaths,feed_kg,feed_cost_kes,notes`

3. Press **Save** (keep it as **Excel Workbook (*.xlsx)**), then close Excel by Sunday evening.
4. `run.bat` (or the Monday schedule) does the rest.

Good to know:

- Accepted section codes (editable in `config.env`): `BREEDING`, `FARROWING`, `WEANER`, `GROWER`
- Dates can be real Excel dates, or typed as `YYYY-MM-DD` (recommended) or `DD/MM/YYYY`
- Numbers can be typed plainly; Excel number and currency formats are fine
- Formulas are fine as long as the workbook was saved in Excel afterwards
- `notes` is optional and never leaves your computer
- One workbook can hold many weeks. A folder can hold several workbooks and CSV files together; they are merged, and any day entered twice for the same section is flagged and left out until it is fixed
- Do not keep both sample files (`.xlsx` and `.csv`) in the same data folder: they hold the same days, so every row would count as a duplicate

**Prefer CSV?** CSV still works exactly as before. Start from `weekly_operations_template.csv`, save as **CSV UTF-8 (Comma delimited)**, and point `DATA_PATH` at the CSV file or its folder.

---

## How to Restart or Check Status

- **Check if Monday's report went out:** Double-click `run.bat` and press **`5`**. It shows the last week sent and the last 5 lines from `digest.log`.
- **Send manually if the PC was off all week:** Double-click `run.bat` and press **`3`**.
- **Resend a week on purpose** (for example after fixing a rejected row): open Command Prompt in this folder and run:
  ```bat
  venv\Scripts\python.exe weekly_livestock_digest.py --force
  ```
- **Send an older week** (the week ending on a given Sunday):
  ```bat
  venv\Scripts\python.exe weekly_livestock_digest.py --week-ending 2026-11-22 --force
  ```
- **After changing `SCHEDULE_TIME`** in `config.env`, press **`4`** again so Windows picks up the new time.

---

## Troubleshooting

| What you see | What it means | What to do |
|---|---|---|
| `Windows protected your PC` (blue box) | Windows does not recognise a file that came from the internet | Click **More info**, then **Run anyway**. Next time, tick **Unblock** in the ZIP's Properties before extracting |
| `[SETUP ERROR] You opened run.bat from inside a ZIP file preview.` | `run.bat` was double-clicked inside the ZIP | Right-click the ZIP, **Extract All...**, then run `run.bat` from the extracted folder |
| `[SETUP ERROR] Windows Notepad saved your settings as "config.env.txt".` | Notepad added `.txt` to the file name | In File Explorer turn on **View > Show > File name extensions**, rename the file to `config.env` |
| `[SETUP ERROR] Python 3.10 or newer (3.13 recommended) was not found.` | Python is missing or not on PATH | Install Python 3.13 from python.org with **"Add python.exe to PATH"** ticked |
| `[SETUP ERROR] Could not install required packages from requirements.txt.` | No internet during the first install | Reconnect and run `run.bat` again. If it keeps failing, delete the `venv` folder and try again |
| `ANTHROPIC_API_KEY is missing or still a placeholder.` | The API key was not pasted into `config.env` | Paste the real key after `ANTHROPIC_API_KEY=` and save |
| `GMAIL_APP_PASSWORD is missing or still a placeholder.` | The App Password was not pasted | Create a Gmail App Password (2-Step Verification must be on) and paste it |
| `REPORT_RECIPIENTS still has example address(es)` | The `example.com` addresses are still there | Replace them with the managers' real emails |
| `DATA_PATH '...' does not exist.` | The workbook/CSV name or folder is wrong, or the USB/network drive is missing | Fix the path in `config.env`, or reconnect the drive |
| `is missing required column(s)` | Row 1 of the sheet has a wrong or missing column name, or the tool is reading the wrong tab | Copy row 1 from `weekly_operations_template.xlsx`. If the data is on another tab, set `EXCEL_SHEET` |
| `is an older Excel format this tool cannot read` | The file is an old `.xls` (Excel 97-2003) or `.xlsb` workbook | Open it in Excel, **File > Save As > Excel Workbook (*.xlsx)**, and use the new `.xlsx` file |
| `is password-protected` | The workbook has an opening password | In Excel: **File > Info > Protect Workbook > Encrypt with Password**, clear the password, save |
| `is locked by another program` | The workbook is open and locked, or Google Drive/OneDrive is still syncing it | Save and close Excel, wait for the sync icon to finish, run again |
| `could not be opened as an Excel workbook; it may be damaged` | The file is broken or only half-downloaded | Open it in Excel; if it opens, **Save As** `.xlsx` again. If not, restore the last good copy |
| `has no sheet named '...'` | `EXCEL_SHEET` does not match any tab name | Copy the tab name exactly (the message lists the tabs found), or leave `EXCEL_SHEET` blank for the first tab |
| `is a formula with no saved result` | A formula cell was never calculated and saved in Excel | Open the workbook in Excel and press **Save** |
| `is Excel's temporary lock file` | `DATA_PATH` points at a `~$...xlsx` file Excel makes while a workbook is open | Point `DATA_PATH` at the real workbook name (without `~$`) |
| `Email login failed. Double-check GMAIL_ADDRESS and your 16-character GMAIL_APP_PASSWORD` | Gmail refused the login (password changed, App Password removed) | Create a new App Password and paste it into `config.env` |
| `Could not send email after 3 attempts` | Internet was down | Check the router or data bundle, then press **`3`**. The preview was saved locally |
| `failed its certificate check` | PC date/time is wrong, or antivirus is scanning email | Correct the date and time, turn off antivirus "email scanning", try again |
| `Weekly digest for 2026-W47 was already sent. Pass --force to resend.` | That week already went out (protects managers from duplicates) | Nothing to fix. To resend on purpose, use the `--force` command above |
| `Another copy of the weekly digest is already running.` | The Monday task is running right now | Wait 5 minutes and try again |
| `[WARN] No weekly digest sent within the last 8 days.` | The last Monday send did not happen | Press **`3`** to send now, then **`5`** to confirm. If it repeats, contact support |

---

## Common Questions

**1. What happens if there is a power cut or the PC is off on Monday morning?**  
The schedule catches up automatically: when the PC is back on and someone logs in, it runs within a few minutes and retries every 30 minutes for 4 hours. It never sends the same week twice.

**2. Where is the log, and what is in it?**  
`digest.log` in this folder (press **`5`** to see the latest lines). It records times, week numbers and error types only. No herd figures, costs, names, notes or email addresses are written to it.

**3. The email arrived without the management summary. Is something broken?**  
No. If the AI summary service is busy or offline, the email still goes out with all the KPI tables and the line `AI summary unavailable this week.` Every number in the tables is calculated on this PC, not by the AI.

**4. How do we add or remove a manager, or change the send time?**  
Edit `REPORT_RECIPIENTS` (up to 20 addresses, comma-separated) or `SCHEDULE_TIME` (for example `07:30`) in `config.env`, save, then press **`1`** to check. After a time change, press **`4`** again.

**5. Can we move the tool to a new PC?**  
Yes. On the old PC press **`6`** to turn off the schedule. Copy the whole folder (including `config.env`) to the new PC, delete the `venv` folder there, double-click `run.bat`, then press **`1`**, **`3`** and **`4`**.

**6. Can the clerk leave Excel open on Monday morning?**  
It is safer to save and close it on Sunday evening, so Monday's report has the latest saved rows. If the workbook is open, the tool reads the last saved version and ignores Excel's temporary `~$` lock file.

---

## Privacy

- `config.env` holds your passwords and API key. Keep it on this PC only.
- Only the weekly KPI totals are sent to the AI service to write the summary. The raw Excel/CSV rows, the `notes` column and email addresses are never sent to it.
- Reports go only to the addresses in `REPORT_RECIPIENTS`.
