<div align="center">
  <img src="assets/icon.png" alt="MOGU Sheets Logo" width="96" />
  <h1>MOGU Sheets</h1>
  <p><strong> Messy offline PDFs, put to good use.</strong></p>
  <p>A free, offline PDF-to-CSV desktop tool—the final mile for your favorite budgeting apps and Excel, supporting multi-currency English &amp; Chinese statements.</p>
</div>




## Why MOGU Sheets?
- Almost fed all your statements to an AI on a stressful night—then stopped because you didn't want it judging your caffeine intake?
- Tried online transaction aggregators, only to find your neighborhood bank isn't on the list?
- Used preset categorization rules, only for them to still miss your favorite ice cream shop?
- Still loyal to the old-fashioned way with a trusty 10-year Excel spreadsheet?
- Already using Actual Budget, Fava, or similar tools?

**Wishing a clean PDF-to-CSV step could speed up your workflow? Give MOGU Sheets a try!**




## Core Features

### Every Statement in Its Own Drawer
`statement_20260101` vs. `20260101-bank-statement` — whose statement is whose? MOGU Sheets sorts statements from different financial institutions into their matching folders for you.

<div align="center">
  <img src="assets/app preview_folder import.png"  width="500" />
  <br /><br />
  <img src="assets/app preview_sorter folder.png" width="800" />
</div>




### Automatic Table Extraction & Balance Reconciliation
If you've ever dutifully copy-pasted transaction rows out of bank PDFs, your perseverance genuinely deserves a medal. Now, you can do a lot less of that heavy lifting — MOGU extracts your transaction tables, unifies their format, and checks the totals so you only need to focus on spotting edge cases!

<div align="center">
  <img src="assets/app preview_run extraction.png"  width="500" />
  <br /><br />
  <img src="assets/app preview_check table.png" width="800" />
</div>




### Universal CSVs for the Final Mile
Already have a favorite financial analysis tool that loves CSVs? MOGU handles the final mile before import! Download clean, standardized CSV spreadsheets ready to open directly in Excel, Google Sheets, or Notion.

<div align="center">
  <img src="assets/app preview_table export.png"  width="800" />
</div>




### Multi-Currency & English/Chinese Statements
Traveled abroad or juggling accounts in more than one currency? MOGU supports multiple currencies — working best with **USD**, **CNY**, and **EUR** — and handles both English and Chinese statements.

<div align="center">
  <img src="assets/app preview_folder rules.png"  width="600" />
</div>



### No Forced AI — Just the Choice
MOGU Sheets runs 100% locally offline without connecting to any AI *(Note: the very first run downloads the open-source local table-parsing model; after that, everything runs completely offline).*

That said — if you *really* want an AI to help draft your category tagging rules, MOGU can mask your statements locally first. You can copy and paste the masked list into any AI you trust, ask it to generate a JSON rule snippet, and import it back into MOGU with one click. Of course, whether you send anything — and what you send — is always 100% your decision!


<div align="center">
  <img src="assets/app preview_mask files.png"  width="800" />
</div>


### Don't have a bank statement handy?
Try out the full workflow right away with the sample PDF in `test/fixtures/`!

<div align="center">
  <img src="assets/sample_pdf_1.png"  width="550" />
  <br /><br />
  <img src="assets/sample_pdf_2.png"  width="550" />
</div>




## Quick Start

### Option A: Windows Installer (No Python Required — Recommended)

1. Go to the [**Releases**](https://github.com/<your-username>/mogu-sheets/releases) page and download the latest `MOGU-Sheets-Setup-*.exe` installer *(you can also download the sample `JPMogu_Bank_2026_11.pdf` attached there to try the app right away)*.
2. Run the installer and launch **MOGU Sheets** from your Start Menu or Desktop shortcut.

**Note:** The Windows installer is updated periodically for larger milestones. If you want the very latest fixes and updates right away, use **Option B (`git clone`)** below.

**Good to know on launch:**
- **Give it a few seconds to open:** After double-clicking the app icon, it takes a few seconds to start up locally and **will not show a loading cursor right away** — please wait a moment instead of clicking repeatedly.
- **Windows SmartScreen notice:** Because this is an independent non-commercial app without a paid code-signing certificate, Windows may show *"Windows protected your PC"* on first launch — click **More info → Run anyway**.
- **Older Windows 10 PCs:** Requires Microsoft Edge WebView2 Runtime (already pre-installed on Windows 11 and most Windows 10 machines; available free from Microsoft if missing).
- **First-run model download:** On your very first **Start Tidying** run, Docling downloads its open-source table-recognition models locally (internet required once; all subsequent runs work offline).

### Option B: Run from Source — Latest Version (Windows / macOS / Linux)

- **Always up to date:** Cloning the repository (`git clone` / `git pull`) always gives you the newest code, fixes, and bank layout updates right away.
- **Requirements:** Python **3.10+** (**Python 3.12** recommended). On the first **Start Tidying** run, Docling downloads its open-source table-recognition model weights locally before working offline.

```bash
# 1. Clone the repository
git clone https://github.com/<your-username>/mogu-sheets.git
cd mogu-sheets

# 2. Create and activate a virtual environment (recommended)
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Launch the desktop app
python app.py
```

### Running Tests

```bash
# Run fast unit tests
pytest -m "not slow"

# Run the full test suite including end-to-end PDF extraction
pytest
```




## Supported Statements & Privacy Boundaries

- **Built-in Cleaner Plugins (`plugins/cleaners/`)**: Amex (Credit Card & HYSA), Capital One (Credit Card & HYSA), Chase (Credit Card & Checking), Wise (Multi-currency), and Alipay (CNY). Also includes `generic_fallback_cleaner` for standard layouts with clear `Date`, `Description`, and `Amount` columns.
- **Privacy Boundaries**: MOGU Sheets has **no cloud backend, no telemetry, and no built-in AI API calls**. All PDFs, cached JSON tables, and exported CSVs stay inside your local `data/` directory. Nothing ever leaves your machine unless you intentionally copy masked text from Page 3 into an external AI service of your choice.



## Workflow & Architecture

MOGU Sheets runs its entire pipeline locally on your machine, organized as a **1 → 2 → 3** workflow:

```mermaid
flowchart LR
    A[Drop PDF Statements<br/>data/inbox/] -->|Page 1: Organize PDFs<br/>pypdf reads page 1 locally| B[Sort by Account Rules<br/>data/raw/Institution_Currency_Type/]
    B -->|Page 2: Make MOGU Sheet<br/>Docling batch extraction| C[Local Table Cache<br/>data/cache/*.json]
    C --> D[Plugin Cleaning + Balance Check<br/>core/cleaner + plugins]
    D --> E[Simple / Regex Tagging<br/>core/categorizer]
    E --> F[Preview, Reorder Columns & Export<br/>all_transactions_cleaned.csv]

    E -.->|Optional: Page 3 Mask Files<br/>Local Semantic Masking| G[Deduplicated Masked Merchant List<br/>Quick 5-sec human review]
    G -.->|You choose what to paste to any AI| H[Import JSON Rules<br/>Auto-synced back to Page 2]
    H -.-> E
```

**1. Organize PDFs**: Drop multiple PDF statements into the inbox. MOGU peeks only at the filename and **page 1** locally to route files into `<Institution>_<Currency>_<AccountType>/`. Unmatched files go to `Other/`, where you can add keywords and re-sort in one click.
**2. Make MOGU Sheet**: Extracts statement tables in batches and caches them locally (already-cached PDFs are skipped in seconds on future runs). Standardizes sign conventions, reconciles totals against opening/closing balances (**Do the Numbers Add Up?**), lets you test Simple/Regex rules live, drag-reorder columns, and export your CSV.
 **3. Mask Files**: Uses local **Semantic Masking** to automatically strip personal transfers, known names, card/account numbers, order IDs, addresses, and amounts (`[AMOUNT]`), producing a short deduplicated merchant list for a quick 5-second glance before copying. Paste the AI-returned JSON array back to update Page 2 rules automatically.




## License & Artwork Rights

*(Note: This project is released under a non-commercial open-source license. Personal use and community contributions are welcome; commercial resale is prohibited.)*

- Source code is licensed under a non-commercial open-source license (see `LICENSE` in the repository root).
- Custom icons and visual artwork under `assets/` were independently created by the author and may not be used commercially or redistributed in derivative commercial products without permission.




## More Details (Click to Expand)

<details>
<summary><strong>Project Structure &amp; Plugin Development</strong></summary>

```text
mogu-sheets/
├── app.py                     # NiceGUI + pywebview desktop entry point
├── requirements.txt           # Python dependencies
├── assets/                    # App icons (optional banner.png for custom header art)
├── config/                    # Routing rules, category rules, and masking preferences
├── core/
│   ├── settings.py            # Paths, config I/O, ZIP export, and cache cleanup
│   ├── router.py              # Local page-1 text inspection & PDF sorting
│   ├── extractor.py           # Batched Docling PDF table extraction to JSON cache
│   ├── cleaner.py             # Generic fallback cleaner, currency/year logic & reconciliation
│   ├── categorizer.py         # Simple/Regex rule engine, overrides & AI JSON merge
│   └── masker.py              # Strict & Semantic redaction engine + safe AI prompt builder
├── plugins/
│   ├── cleaners/              # Institution-specific cleaner plugins
│   └── maskers/               # Statement-specific redaction hooks (e.g. alipay_masker.py)
├── ui/
│   ├── page_organize.py       # Page 1: Upload, routing rules & workspace explorer
│   ├── page_rules.py          # Page 2: Extraction, reconciliation, tagging & CSV preview
│   └── page_masker.py         # Page 3: Masking prefs, merchant export & AI JSON import
├── data/                      # Local workspace (inbox / raw / cache / output, gitignored)
└── test/                      # Unit tests and end-to-end PDF fixtures
```

### Adding a Custom Bank Cleaner Plugin
Create a `.py` file under `plugins/cleaners/`, specify `ACCOUNT_PREFIXES`, and implement `clean_statement`:

```python
import pandas as pd
from core.cleaner import STANDARD_COLUMNS

ACCOUNT_PREFIXES = ("MyBank_",)

def clean_statement(raw_tables: list[dict], source_file: str, account: str) -> pd.DataFrame:
    # Parse each table dict ("columns", "data") from raw_tables
    # Return a DataFrame containing STANDARD_COLUMNS
    return pd.DataFrame(columns=STANDARD_COLUMNS)
```

Similarly, any `.py` file in `plugins/maskers/` defining `mask_*` functions is automatically loaded into the local redaction pipeline.

</details>

<details>
<summary><strong>Known Limitations &amp; How to Report Unsupported Bank Layouts</strong></summary>

- **Scanned PDFs**: Pure image-based PDFs require checking **Enable OCR** on Page 2, which takes noticeably longer locally; keep OCR unchecked for digital PDFs.
- **Multi-Page & Complex Layouts**: Bank PDF layouts can vary significantly across card products and statement years, occasionally causing missed or shifted rows. Always glance at **Do the Numbers Add Up?** on Page 2 after tidying to verify extracted totals against statement balances.
- **How to Safely Report an Unsupported Layout**:
  1. Go to Page 3 (**Mask Files**) and click **Generate Masked Table** to produce a strictly redacted Markdown preview (names, numbers, amounts, and merchant words are truncated or replaced).
  2. Quickly review the output to ensure no personal information remains.
  3. Paste the masked table into a **GitHub Issue** so support for that layout can be added.

</details>

<details>
<summary><strong>The Story Behind MOGU &amp; AI Collaboration Note</strong></summary>

### What Does "MOGU" Mean?
**MOGU** stands for **"Messy offline PDFs, put to good use."** — and it is also the Chinese pinyin for *mushroom* (蘑菇). The app's purple color palette is inspired by a striking violet mushroom, **Spotted Cort** (*Cortinarius iodes*), if you'd like to look it up!

### Why Is MOGU Free?
Understanding your own finances shouldn't become another source of financial stress — and it certainly shouldn't come at the price of giving up your privacy.

Hopefully, MOGU brings a little fun to the chore of tidying up statements and makes stress-free expense tracking accessible to everyone.

### AI Collaboration Note
AI-assisted coding and English translation/polishing were used during the development of this project. The project concept, product positioning, core Chinese promotional copy, demo table transaction copy, app icons, and the sample test PDF (with the exception of its AI-drafted *Important Notice* section) were created by the author.

</details>