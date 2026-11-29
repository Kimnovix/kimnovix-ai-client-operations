"""
Week 7 - Day 34: Client Delivery Packager & Handover Verifier
-------------------------------------------------------------
Builds a clean client delivery folder and .zip archive from the finalized
Week 7 files, verifying that no secrets (config.env) or runtime files
(*.log, digest_state.json, digest.lock, digest_preview*.html) are included,
and that no shipped file contains a real API key or the developer's own
config.env values. Also writes blank CSV and Excel (.xlsx) templates from the
core column list, plus a ready-to-test sample_weekly_operations.xlsx built from
the sample CSV, so testers can work in Excel from the first minute. The packaged
config.env.example points DATA_PATH at that Excel sample, and --sample-week-ending
moves the packaged sample dates forward by whole weeks so a tester's first run
reports a full week instead of "No data received".

Run from the repository root (Python 3.13 venv):
    python week7\\package_delivery.py --self-test
    python week7\\package_delivery.py
    python week7\\package_delivery.py --walkthrough walkthrough.mp4 --invoice invoice.pdf
    python week7\\package_delivery.py --sample-week-ending 2026-11-29
"""

import argparse
import contextlib
import csv
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from decimal import Decimal
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

# Ensure week7/ is importable whether invoked from repo root or inside week7/
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# Reuse Day 32 and Day 33 modules directly (never duplicate core/digest logic)
import weekly_livestock_core as core
import weekly_livestock_digest as digest
from dotenv import dotenv_values

DEFAULT_OUTPUT_DIR = BASE_DIR / "delivery_build"
BUNDLE_ROOT_NAME = "nova-highlands-weekly-digest-delivery"
APP_SUBDIR_NAME = "weekly_digest"

# Allow-list of files shipped to the client. Anything outside this list is never copied.
PACKAGE_FILES: Tuple[str, ...] = (
    "weekly_livestock_core.py",
    "weekly_livestock_digest.py",
    "config.env.example",
    "sample_weekly_operations.csv",
    "requirements.txt",
    "run.bat",
    "README.md",
)

# Explicit block-list checked a second time before writing every entry into the ZIP
FORBIDDEN_FILENAMES = frozenset(
    {
        "config.env",
        "config.env.txt",
        ".env",
        ".env.txt",
        "digest_state.json",
        "digest.lock",
    }
)
FORBIDDEN_SUFFIXES = (".log", ".tmp", ".pyc")

# Blank clerk templates, generated from core.CSV_COLUMNS (single source of truth)
TEMPLATE_CSV_NAME = "weekly_operations_template.csv"
TEMPLATE_XLSX_NAME = "weekly_operations_template.xlsx"
# Excel copy of sample_weekly_operations.csv with native dates and numbers
SAMPLE_CSV_NAME = "sample_weekly_operations.csv"
SAMPLE_XLSX_NAME = "sample_weekly_operations.xlsx"
XLSX_SHEET_TITLE = "Daily Records"
# The repo sample covers 9-22 Nov 2026; its reporting week ends on this Sunday.
SAMPLE_BASE_WEEK_ENDING = date(2026, 11, 22)
# The delivered settings file opens on the Excel sample, so testers try Excel first.
PACKAGED_DATA_PATH = SAMPLE_XLSX_NAME
CONFIG_EXAMPLE_NAME = "config.env.example"
README_NAME = "README.md"
# Placeholders in the client guide that --support-phone / --support-email replace in the ZIP copy only
SUPPORT_PHONE_PLACEHOLDER = "+254 7XX XXX XXX"
SUPPORT_EMAIL_PLACEHOLDER = "support@example.com"
GENERATED_FILES: Tuple[str, ...] = (TEMPLATE_CSV_NAME, TEMPLATE_XLSX_NAME, SAMPLE_XLSX_NAME)

# Shape of a real Anthropic key (sk-ant-api03-..., sk-ant-admin01-...). The config.env.example
# placeholder "sk-ant-paste-your-real-key-here" does not match.
REAL_KEY_PATTERN = re.compile(r"sk-ant-(?:api|admin)\d{2}-[A-Za-z0-9_-]{20,}")
# Values from the developer's local config.env that must never appear in a shipped file
SECRET_CONFIG_KEYS = ("ANTHROPIC_API_KEY", "GMAIL_APP_PASSWORD", "GMAIL_ADDRESS")
TEXT_SUFFIXES = (".py", ".md", ".txt", ".csv", ".bat", ".example", ".env")


@dataclass(frozen=True)
class DeliveryBundle:
    """Paths and manifest returned after building a delivery archive."""

    bundle_dir: Path
    zip_path: Path
    packaged_files: Tuple[str, ...]
    zip_fallback_used: bool = False


# --------------------------------------------------------------------------- #
# Safety Checks & Atomic File Swap
# --------------------------------------------------------------------------- #
def _is_forbidden_entry(name: str) -> bool:
    """Returns True if a path looks like a secret, runtime log, state, or cache file."""
    low = Path(name).name.lower()
    if low in FORBIDDEN_FILENAMES:
        return True
    if low.startswith("digest_preview") and low.endswith(".html"):
        return True
    if low.startswith(("~$", ".~lock.")):  # Excel / LibreOffice lock files for an open workbook
        return True
    if ".log." in low or low.endswith(FORBIDDEN_SUFFIXES):
        return True
    if "__pycache__" in Path(name).parts:
        return True
    return False


def _local_secret_values(config_path: Path) -> List[str]:
    """
    Reads the developer's own config.env (if present) with the digest's encoding-aware
    reader and returns the real secret values (placeholders and short values skipped).
    Never printed or logged: only used to prove they are absent from shipped files.
    """
    if not config_path.is_file():
        return []
    try:
        text = digest.read_config_text(config_path)
    except digest.ConfigError:
        return []
    values = dotenv_values(stream=io.StringIO(text), interpolate=False)
    found: List[str] = []
    for key in SECRET_CONFIG_KEYS:
        val = (values.get(key) or "").strip()
        low = val.lower()
        if (
            len(val) < 8
            or low in digest.PLACEHOLDER_VALUES
            or low.endswith(digest.PLACEHOLDER_EMAIL_DOMAINS)
            or "paste-" in low
        ):
            continue
        found.append(val)
        if " " in val:
            found.append(val.replace(" ", ""))  # App Password with spaces removed
    return found


def _xlsx_text(path: Path) -> Optional[str]:
    """
    The readable text inside a workbook. An .xlsx is a ZIP of XML parts, so scanning its
    raw bytes would only see compressed noise; the XML parts are decoded instead.
    Returns None when the file is not a valid workbook.
    """
    try:
        with zipfile.ZipFile(path) as zf:
            parts = [
                zf.read(info).decode("utf-8", errors="replace")
                for info in zf.infolist()
                if info.filename.lower().endswith((".xml", ".rels"))
            ]
    except (zipfile.BadZipFile, OSError, KeyError):
        return None
    return "\n".join(parts)


def _scan_for_secrets(files: Sequence[Path], secret_values: Sequence[str]) -> List[str]:
    """Returns 'file: reason' for every shipped text file or workbook holding a real key or a local secret."""
    problems: List[str] = []
    for path in files:
        low = path.name.lower()
        if low.endswith(core.EXCEL_SUFFIXES):
            text = _xlsx_text(path)
            if text is None:
                problems.append(f"{path.name}: is not a valid .xlsx workbook")
                continue
        elif low.endswith(TEXT_SUFFIXES):
            text = path.read_bytes().decode("utf-8", errors="replace")
        else:
            continue
        if REAL_KEY_PATTERN.search(text):
            problems.append(f"{path.name}: contains a real-looking Anthropic API key")
        if any(val in text for val in secret_values):
            problems.append(f"{path.name}: contains a value copied from your private config.env")
    return problems


def _clear_readonly_and_retry(func: Callable[[str], None], path: str, exc: BaseException) -> None:
    """
    rmtree helper for Windows: a read-only flag on a folder (set by some sync tools and by
    Explorer folder customisation) makes RemoveDirectory fail with "Access is denied".
    Clear the flag and try once more; anything still failing is re-raised.
    """
    if not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    func(path)


def _atomic_replace_file(tmp_path: Path, target_path: Path) -> Path:
    """
    Swaps a completed temp file into target_path with short retries.
    If Windows keeps target_path locked (e.g. ZIP open in File Explorer),
    writes a timestamped fallback copy instead of crashing.
    """
    for attempt in range(3):
        try:
            os.replace(tmp_path, target_path)
            return target_path
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))

    stamp = datetime.now(core.EAT).strftime("%Y%m%d_%H%M%S_%f")
    fallback = target_path.with_name(f"{target_path.stem}_{stamp}{target_path.suffix}")
    os.replace(tmp_path, fallback)
    return fallback


# --------------------------------------------------------------------------- #
# Packaged-copy edits (never applied to the repo files)
# --------------------------------------------------------------------------- #
def sample_shift_days(sample_week_ending: Optional[date]) -> int:
    """Whole-week offset from the repo sample's last week to the requested Sunday."""
    if sample_week_ending is None:
        return 0
    if sample_week_ending.weekday() != 6:
        raise ValueError(
            f"--sample-week-ending {sample_week_ending.isoformat()} is a "
            f"{sample_week_ending.strftime('%A')}; use a Sunday, for example 2026-11-29."
        )
    return (sample_week_ending - SAMPLE_BASE_WEEK_ENDING).days  # a multiple of 7: both are Sundays


def shift_sample_csv(csv_path: Path, days: int) -> int:
    """
    Moves every readable date in the packaged sample CSV by `days`, keeping its format
    (YYYY-MM-DD or DD/MM/YYYY). Rows whose date does not parse are left exactly as they
    are, so planted bad rows stay bad for the same reason. Returns the number of dates moved.
    """
    if days == 0:
        return 0
    raw = csv_path.read_bytes()
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        return 0
    date_col = [core._normalize_header(h) for h in rows[0]].index("date")
    moved = 0
    for row in rows[1:]:
        if date_col >= len(row):
            continue
        cell = row[date_col].strip()
        try:
            day = core._parse_date(cell)
        except ValueError:
            continue
        new_day = day + timedelta(days=days)
        row[date_col] = new_day.strftime("%d/%m/%Y") if "/" in cell else new_day.isoformat()
        moved += 1
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator=newline).writerows(rows)
    data = out.getvalue().encode("utf-8")
    csv_path.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + data)
    return moved


def point_config_at(config_path: Path, data_path: str) -> None:
    """Sets the single DATA_PATH line of the packaged config.env.example, keeping line endings."""
    text = config_path.read_bytes().decode("utf-8")
    pattern = re.compile(r"^DATA_PATH=[^\r\n]*", flags=re.MULTILINE)
    if len(pattern.findall(text)) != 1:
        raise ValueError(f"'{config_path.name}' must hold exactly one DATA_PATH= line to package it.")
    config_path.write_bytes(pattern.sub(f"DATA_PATH={data_path}", text).encode("utf-8"))


def fill_support_contacts(readme_path: Path, phone: Optional[str], email: Optional[str]) -> None:
    """Puts real support contacts into the packaged client guide (the repo copy keeps placeholders)."""
    text = readme_path.read_text(encoding="utf-8")
    for value, placeholder in ((phone, SUPPORT_PHONE_PLACEHOLDER), (email, SUPPORT_EMAIL_PLACEHOLDER)):
        if not value:
            continue
        clean = " ".join(value.split())
        if "`" in clean:
            raise ValueError("Support contacts cannot contain the ` character.")
        text = text.replace(placeholder, clean)
    readme_path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Excel Templates (openpyxl write mode; the core loader reads them back in tests)
# --------------------------------------------------------------------------- #
def _sample_cell(column: str, raw: str) -> object:
    """
    CSV text -> the native value a clerk typing in Excel would produce. Text that does
    not parse (the sample's planted bad row) stays text, so the Excel sample is rejected
    for exactly the same reasons as the CSV.
    """
    text = raw.strip()
    if not text:
        return None
    try:
        if column == "date":
            return core._parse_date(text)
        if column in core.COUNT_COLUMNS:
            return core._parse_count(text, column)
        if column in ("feed_kg", "feed_cost_kes"):
            return float(core._parse_decimal(text, column))  # Excel stores numbers as floats
    except ValueError:
        return raw
    return raw


def write_xlsx(path: Path, rows: Sequence[Sequence[object]] = ()) -> Path:
    """Writes a one-sheet workbook: bold, frozen header from core.CSV_COLUMNS, then rows."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError as err:
        raise RuntimeError(
            "openpyxl is not installed; run: python -m pip install -r requirements.txt"
        ) from err
    wb = Workbook()
    ws = wb.active
    ws.title = XLSX_SHEET_TITLE
    ws.append(list(core.CSV_COLUMNS))
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for values in rows:
        ws.append(list(values))
    for (first_cell,) in ws.iter_rows(min_row=2, max_col=1):
        if isinstance(first_cell.value, date):
            first_cell.number_format = "yyyy-mm-dd"
    for position, name in enumerate(core.CSV_COLUMNS, start=1):
        letter = ws.cell(row=1, column=position).column_letter
        ws.column_dimensions[letter].width = 34 if name == "notes" else max(12, len(name) + 3)
    ws.freeze_panes = "A2"
    try:
        wb.save(path)
    finally:
        wb.close()
    return path


def write_sample_xlsx(csv_path: Path, xlsx_path: Path) -> Path:
    """Excel twin of the sample CSV (same rows, same order, native dates and numbers)."""
    text = csv_path.read_bytes().decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text, newline=""))
    header = next(reader, [])
    if [core._normalize_header(h) for h in header] != list(core.CSV_COLUMNS):
        raise ValueError(f"'{csv_path.name}' header does not match core.CSV_COLUMNS")
    rows = []
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue
        padded = list(cells) + [""] * (len(core.CSV_COLUMNS) - len(cells))
        rows.append([_sample_cell(col, padded[i]) for i, col in enumerate(core.CSV_COLUMNS)])
    return write_xlsx(xlsx_path, rows)


# --------------------------------------------------------------------------- #
# Delivery Folder & ZIP Builder
# --------------------------------------------------------------------------- #
def build_delivery_package(
    *,
    source_dir: Path = BASE_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    walkthrough_path: Optional[Path] = None,
    invoice_path: Optional[Path] = None,
    secrets_config_path: Optional[Path] = None,
    sample_week_ending: Optional[date] = None,
    support_phone: Optional[str] = None,
    support_email: Optional[str] = None,
) -> DeliveryBundle:
    """
    Assembles a clean client handover folder and matching .zip file:
      nova-highlands-weekly-digest-delivery/
        weekly_digest/   -> 7 allow-listed app files (run.bat normalized to CRLF)
                            + blank weekly_operations_template.csv / .xlsx
                            + sample_weekly_operations.xlsx (Excel copy of the sample CSV)
        walkthrough.*    -> optional client walkthrough video
        invoice.*        -> optional PDF invoice
    The packaged config.env.example reads the Excel sample. With sample_week_ending (a
    Sunday), the packaged sample dates move by whole weeks so that week is the last one.
    """
    # Step 1: Fail upfront on a missing delivery file or a non-Sunday sample date
    shift_days = sample_shift_days(sample_week_ending)
    missing = [name for name in PACKAGE_FILES if not (source_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(
            f"Cannot build delivery package; missing required file(s) in '{source_dir}': "
            + ", ".join(missing)
        )

    # Step 2: Validate optional walkthrough/invoice files and block accidental secret bundling
    extras: List[Tuple[Path, str]] = []
    for label, ext_path in (("walkthrough", walkthrough_path), ("invoice", invoice_path)):
        if ext_path is None:
            continue
        resolved = ext_path.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Optional {label} file not found: '{resolved}'")
        if _is_forbidden_entry(resolved.name):
            raise ValueError(f"Refusing to bundle sensitive/runtime file: '{resolved.name}'")
        extras.append((resolved, resolved.name))

    # Step 3: Recreate a clean staging folder so stale files from old builds cannot linger
    output_dir.mkdir(parents=True, exist_ok=True)
    bundle_dir = output_dir / BUNDLE_ROOT_NAME
    app_dir = bundle_dir / APP_SUBDIR_NAME
    if bundle_dir.exists():
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(bundle_dir, onexc=_clear_readonly_and_retry)
            else:  # Python 3.10/3.11 only offer onerror (exc_info tuple)
                shutil.rmtree(bundle_dir, onerror=lambda f, p, ei: _clear_readonly_and_retry(f, p, ei[1]))
        except PermissionError as err:
            # Windows refuses to delete a folder that File Explorer, a terminal, or a running
            # run.bat has open. Say which folder, instead of a bare "[WinError 5]".
            raise RuntimeError(
                f"Could not clear the previous build in '{bundle_dir}' ({err.strerror or err}). "
                "Close any File Explorer window, terminal or run.bat that is open inside it, then run again."
            ) from err
    app_dir.mkdir(parents=True, exist_ok=True)

    # Step 4: Copy only allow-listed files; enforce Windows CRLF on .bat launchers.
    # copyfile (not copy2) so a read-only source never makes the next rebuild's rmtree fail
    # on Windows, and odd source timestamps (pre-1980) cannot break the ZIP writer.
    for name in PACKAGE_FILES:
        src = source_dir / name
        dst = app_dir / name
        if name.lower().endswith(".bat"):
            raw = src.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            dst.write_bytes(raw)
        else:
            shutil.copyfile(src, dst)

    # Blank clerk templates: header row taken from the core loader's own column list
    (app_dir / TEMPLATE_CSV_NAME).write_bytes((",".join(core.CSV_COLUMNS) + "\r\n").encode("utf-8"))
    write_xlsx(app_dir / TEMPLATE_XLSX_NAME)
    # Packaged copies only: dated sample, Excel-first settings, optional real support contacts
    shift_sample_csv(app_dir / SAMPLE_CSV_NAME, shift_days)
    write_sample_xlsx(app_dir / SAMPLE_CSV_NAME, app_dir / SAMPLE_XLSX_NAME)
    point_config_at(app_dir / CONFIG_EXAMPLE_NAME, PACKAGED_DATA_PATH)
    fill_support_contacts(app_dir / README_NAME, support_phone, support_email)

    for src, target_name in extras:
        shutil.copyfile(src, bundle_dir / target_name)

    # Step 4b: Content scan. A real key pasted into config.env.example, or any value from the
    # developer's private config.env, stops the build before a ZIP exists.
    secrets_cfg = secrets_config_path if secrets_config_path is not None else source_dir / "config.env"
    problems = _scan_for_secrets(
        [p for p in app_dir.iterdir() if p.is_file()], _local_secret_values(secrets_cfg)
    )
    if problems:
        shutil.rmtree(bundle_dir, ignore_errors=True)
        raise ValueError("Refusing to package; secret found in shipped file(s):\n  - " + "\n  - ".join(problems))

    # Step 5: Write the ZIP via a unique temp file in output_dir, then swap atomically
    zip_target = output_dir / f"{BUNDLE_ROOT_NAME}.zip"
    fd, tmp_name = tempfile.mkstemp(dir=output_dir, prefix=zip_target.name + ".", suffix=".tmp")
    os.close(fd)
    tmp_zip = Path(tmp_name)
    entries: List[str] = []

    try:
        with zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(bundle_dir.rglob("*")):
                if not item.is_file():
                    continue
                rel = item.relative_to(output_dir).as_posix()
                # Second line of defense: abort immediately if a forbidden file somehow entered staging
                if _is_forbidden_entry(rel):
                    raise RuntimeError(f"Blocked forbidden file from delivery ZIP: {rel}")
                zf.write(item, arcname=rel)
                entries.append(rel)
        os.chmod(tmp_zip, 0o644)  # mkstemp creates 0600; the client copy should be readable normally
        written_zip = _atomic_replace_file(tmp_zip, zip_target)
    finally:
        # Clean up temp file if an exception occurred before os.replace()
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass

    return DeliveryBundle(
        bundle_dir=bundle_dir,
        zip_path=written_zip,
        packaged_files=tuple(entries),
        zip_fallback_used=written_zip != zip_target,
    )


# --------------------------------------------------------------------------- #
# Self-Test Suite (all existing Core+Digest checks + Packaging checks)
# --------------------------------------------------------------------------- #
def _run_packager_checks(check: Callable[..., None], mock) -> None:
    """Checks 31-45 for the delivery packager and Excel input. Runs inside the no-network guards."""
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        fake_src = tmp / "src_week7"
        fake_src.mkdir()
        no_secrets_cfg = tmp / "no_config.env"  # isolates tests from the developer's real config.env

        # Copy the 7 delivery files into an isolated temp source folder
        for name in PACKAGE_FILES:
            src_file = BASE_DIR / name
            if src_file.is_file():
                shutil.copyfile(src_file, fake_src / name)
            else:
                (fake_src / name).write_text(f"stub {name}\n", encoding="utf-8")

        # Plant sensitive/runtime files in fake_src to prove they never enter the delivery ZIP
        (fake_src / "config.env").write_text("ANTHROPIC_API_KEY=sk-ant-secret\n", encoding="utf-8")
        (fake_src / "config.env.txt").write_text("secret\n", encoding="utf-8")
        (fake_src / "digest.log").write_text("log line\n", encoding="utf-8")
        (fake_src / "digest.log.1").write_text("rotated log\n", encoding="utf-8")
        (fake_src / "core.log").write_text("core log line\n", encoding="utf-8")
        (fake_src / "digest_state.json").write_text('{"sent_weeks":{}}\n', encoding="utf-8")
        (fake_src / "digest.lock").write_bytes(b"0")
        (fake_src / "digest_preview.html").write_text("<html>private</html>", encoding="utf-8")
        (fake_src / "digest_preview_20261123_071000_000001.html").write_text("<html>x</html>", encoding="utf-8")
        (fake_src / "~$sample_weekly_operations.xlsx").write_bytes(b"\x00lock")

        out_dir = tmp / "delivery_out"
        bundle = build_delivery_package(
            source_dir=fake_src, output_dir=out_dir, secrets_config_path=no_secrets_cfg
        )
        app_prefix = f"{BUNDLE_ROOT_NAME}/{APP_SUBDIR_NAME}"
        with zipfile.ZipFile(bundle.zip_path, "r") as zf:
            zip_names = zf.namelist()
            bat_bytes = zf.read(f"{app_prefix}/run.bat")
            template_bytes = zf.read(f"{app_prefix}/{TEMPLATE_CSV_NAME}")
            template_xlsx_bytes = zf.read(f"{app_prefix}/{TEMPLATE_XLSX_NAME}")
            sample_xlsx_bytes = zf.read(f"{app_prefix}/{SAMPLE_XLSX_NAME}")

        # Check 31: Exact manifest (7 files + 3 generated files) present and run.bat uses CRLF only
        expected_entries = {f"{app_prefix}/{f}" for f in PACKAGE_FILES + GENERATED_FILES}
        has_crlf = b"\r\n" in bat_bytes and b"\n" not in bat_bytes.replace(b"\r\n", b"")
        check(
            "31 Delivery ZIP holds exactly the 7 manifest files + CSV/XLSX templates + XLSX sample; run.bat is CRLF",
            set(zip_names) == expected_entries and has_crlf,
            f"missing={expected_entries - set(zip_names)} extra={set(zip_names) - expected_entries} "
            f"has_crlf={has_crlf}",
        )

        # Check 32: Zero secrets or runtime files leaked into staging folder or ZIP
        folder_names = [p.name for p in bundle.bundle_dir.rglob("*") if p.is_file()]
        leaked = [n for n in folder_names + zip_names if _is_forbidden_entry(n)]
        check(
            "32 Secret & runtime leak guard: config.env, logs, state, locks (incl. Excel ~$) and previews excluded",
            not leaked and "config.env" not in folder_names,
            f"leaked={leaked}",
        )

        # Check 33: Optional walkthrough + invoice bundle at root; missing file raises FileNotFoundError
        fake_vid = tmp / "walkthrough.mp4"
        fake_inv = tmp / "invoice.pdf"
        fake_vid.write_bytes(b"fake-mp4")
        fake_inv.write_bytes(b"fake-pdf")
        out_with_extras = tmp / "delivery_extras"
        bundle2 = build_delivery_package(
            source_dir=fake_src,
            output_dir=out_with_extras,
            walkthrough_path=fake_vid,
            invoice_path=fake_inv,
            secrets_config_path=no_secrets_cfg,
        )
        missing_caught = False
        try:
            build_delivery_package(
                source_dir=fake_src,
                output_dir=out_with_extras,
                invoice_path=tmp / "does_not_exist.pdf",
                secrets_config_path=no_secrets_cfg,
            )
        except FileNotFoundError:
            missing_caught = True
        check(
            "33 Optional walkthrough & invoice placed at bundle root; missing file fails clearly",
            f"{BUNDLE_ROOT_NAME}/walkthrough.mp4" in bundle2.packaged_files
            and f"{BUNDLE_ROOT_NAME}/invoice.pdf" in bundle2.packaged_files
            and missing_caught,
            f"files={bundle2.packaged_files} missing_caught={missing_caught}",
        )

        # Check 34: Locked ZIP falls back to a timestamped copy with no leftover .tmp files
        out_locked = tmp / "delivery_locked"
        expected_zip = out_locked / f"{BUNDLE_ROOT_NAME}.zip"
        real_replace = os.replace

        def sim_lock(src, dst):
            if Path(dst) == expected_zip:
                raise PermissionError(13, "ZIP open in Explorer", str(dst))
            return real_replace(src, dst)

        with mock.patch.object(os, "replace", side_effect=sim_lock), \
             mock.patch.object(time, "sleep"):
            bundle3 = build_delivery_package(
                source_dir=fake_src, output_dir=out_locked, secrets_config_path=no_secrets_cfg
            )
        check(
            "34 Locked ZIP saves timestamped fallback cleanly with zero .tmp files left behind",
            bundle3.zip_path != expected_zip
            and bundle3.zip_fallback_used
            and bundle3.zip_path.is_file()
            and zipfile.is_zipfile(bundle3.zip_path)
            and not list(out_locked.glob("*.tmp")),
            f"zip={bundle3.zip_path} fallback={bundle3.zip_fallback_used}",
        )

        # Check 35: Content scan blocks a real-looking key in config.env.example and any value
        # copied from the developer's own config.env; no ZIP and no staging folder left behind.
        # The fake key is assembled at runtime so this file never contains a key-shaped string.
        fake_key = "sk-ant-" + "api03-" + "Z" * 40
        leaky_src = tmp / "src_leaky"
        shutil.copytree(fake_src, leaky_src)
        example = leaky_src / "config.env.example"
        example.write_text(
            example.read_text(encoding="utf-8").replace("sk-ant-paste-your-real-key-here", fake_key),
            encoding="utf-8",
        )
        out_leaky = tmp / "delivery_leaky"
        key_blocked = False
        try:
            build_delivery_package(source_dir=leaky_src, output_dir=out_leaky, secrets_config_path=no_secrets_cfg)
        except ValueError as err:
            key_blocked = "config.env.example" in str(err) and fake_key not in str(err)

        dev_cfg = tmp / "dev_config.env"
        dev_cfg.write_bytes(
            "ANTHROPIC_API_KEY=local-dev-key-value-123\nGMAIL_APP_PASSWORD=wxyz abcd efgh ijkl\n".encode("utf-16")
        )
        pw_src = tmp / "src_pw"
        shutil.copytree(fake_src, pw_src)
        with open(pw_src / "README.md", "a", encoding="utf-8") as fh:
            fh.write("\nTest password: wxyzabcdefghijkl\n")
        pw_blocked = False
        try:
            build_delivery_package(source_dir=pw_src, output_dir=tmp / "delivery_pw", secrets_config_path=dev_cfg)
        except ValueError as err:
            pw_blocked = "README.md" in str(err) and "wxyz" not in str(err)
        clean_ok = build_delivery_package(
            source_dir=fake_src, output_dir=tmp / "delivery_clean", secrets_config_path=dev_cfg
        ).zip_path.is_file()
        check(
            "35 Content scan blocks real-looking API key and local config.env values (UTF-16 config read)",
            key_blocked
            and pw_blocked
            and clean_ok
            and not (out_leaky / f"{BUNDLE_ROOT_NAME}.zip").exists()
            and not (out_leaky / BUNDLE_ROOT_NAME).exists(),
            f"key_blocked={key_blocked} pw_blocked={pw_blocked} clean_ok={clean_ok}",
        )

        # Check 36: CSV template header is exactly what the real core loader accepts
        template_path = tmp / TEMPLATE_CSV_NAME
        template_path.write_bytes(template_bytes)
        try:
            rows, rejected = core.load_csv_file(template_path, date(2026, 11, 28))
            template_ok = rows == [] and rejected == []
            template_err = ""
        except core.InputError as err:
            template_ok, template_err = False, str(err)
        check(
            "36 Blank CSV template uses core.CSV_COLUMNS and loads cleanly in the real CSV loader",
            template_ok and template_bytes.decode("utf-8").strip() == ",".join(core.CSV_COLUMNS),
            f"err={template_err!r}",
        )

    # Check 37: The real week7 source is delivery-ready: every manifest file exists, every
    # run.bat menu flag is a real weekly_livestock_digest.py option, README code fences close,
    # and the real files pass the same content scan used at build time.
    missing_real = [n for n in PACKAGE_FILES if not (BASE_DIR / n).is_file()]
    bad_flags: List[str] = []
    fences_ok = False
    real_problems: List[str] = []
    if not missing_real:
        bat_text = (BASE_DIR / "run.bat").read_text(encoding="utf-8", errors="replace")
        flags = sorted(set(re.findall(r"weekly_livestock_digest\.py\"?\s+(--[a-z-]+)", bat_text)))
        for flag in flags:
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    digest.parse_args([flag])
            except SystemExit:
                bad_flags.append(flag)
        if not flags:
            bad_flags.append("(no menu flags found)")
        readme_text = (BASE_DIR / "README.md").read_text(encoding="utf-8", errors="replace")
        fences_ok = len(re.findall(r"^\s*```", readme_text, flags=re.MULTILINE)) % 2 == 0
        real_problems = _scan_for_secrets(
            [BASE_DIR / n for n in PACKAGE_FILES], _local_secret_values(BASE_DIR / "config.env")
        )
    check(
        "37 Real week7 files: manifest complete, run.bat flags valid, README fences closed, no secrets",
        not missing_real and not bad_flags and fences_ok and not real_problems,
        f"missing={missing_real} bad_flags={bad_flags} fences_ok={fences_ok} problems={real_problems}",
    )

    # Checks 38-45: Excel input, using the workbooks the build above just produced
    with tempfile.TemporaryDirectory() as excel_tmp:
        _run_excel_checks(check, Path(excel_tmp), template_xlsx_bytes, sample_xlsx_bytes)

    # Check 46: dated delivery build for the week a tester first runs it
    with tempfile.TemporaryDirectory() as refresh_tmp:
        _run_sample_refresh_check(check, Path(refresh_tmp))


def _run_sample_refresh_check(check: Callable[..., None], tmp: Path) -> None:
    """
    Check 46: --sample-week-ending 2026-11-29 moves both packaged samples by 7 days, so a
    tester running on Monday 30 Nov 2026 gets 2026-W48 with the same KPIs and flags; the
    packaged config.env.example reads the .xlsx sample; the repo files are untouched.
    """
    import hashlib
    from unittest import mock

    def digest_of(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    repo_files = (core.DEFAULT_CSV_PATH, BASE_DIR / CONFIG_EXAMPLE_NAME, BASE_DIR / README_NAME)
    before = {p: digest_of(p) for p in repo_files}
    no_secrets_cfg = tmp / "no_config.env"
    fake_phone = "+254 700 000 001"

    with mock.patch.object(core, "CORE_LOG_PATH", tmp / "core.log"), \
         mock.patch.object(core, "EXCEL_SHEET", None):
        base = core.generate_weekly_report([core.DEFAULT_CSV_PATH], today=date(2026, 11, 25), dry_run=True)
        bundle = build_delivery_package(
            source_dir=BASE_DIR, output_dir=tmp / "dated", secrets_config_path=no_secrets_cfg,
            sample_week_ending=date(2026, 11, 29), support_phone=fake_phone,
        )
        app_dir = bundle.bundle_dir / APP_SUBDIR_NAME
        monday = date(2026, 11, 30)
        shifted_csv = core.generate_weekly_report([app_dir / SAMPLE_CSV_NAME], today=monday, dry_run=True)
        shifted_xlsx = core.generate_weekly_report([app_dir / SAMPLE_XLSX_NAME], today=monday, dry_run=True)

        non_sunday_msg = ""
        try:
            build_delivery_package(
                source_dir=BASE_DIR, output_dir=tmp / "not_sunday", secrets_config_path=no_secrets_cfg,
                sample_week_ending=date(2026, 11, 30),
            )
        except ValueError as err:
            non_sunday_msg = str(err)

    base_payload, csv_payload = json.loads(base.kpi_json), json.loads(shifted_csv.kpi_json)
    same_figures = all(
        csv_payload[key] == base_payload[key] for key in ("farm_wide", "sections", "flags", "data_quality")
    )
    packaged_cfg = (app_dir / CONFIG_EXAMPLE_NAME).read_text(encoding="utf-8")
    repo_cfg = (BASE_DIR / CONFIG_EXAMPLE_NAME).read_text(encoding="utf-8")
    packaged_readme = (app_dir / README_NAME).read_text(encoding="utf-8")
    farm = shifted_xlsx.report.current["FARM"]
    check(
        "46 --sample-week-ending 2026-11-29: CSV + XLSX samples give 2026-W48 on 30 Nov with KES 1,432,656, "
        "same 4 flags and 2 bad rows; packaged config reads the .xlsx; repo files untouched",
        shifted_csv.report.iso_week == "2026-W48" and shifted_xlsx.report.iso_week == "2026-W48"
        and shifted_xlsx.kpi_json == shifted_csv.kpi_json
        and farm is not None and core.kes_whole(farm.feed_cost_kes) == Decimal("1432656")
        and same_figures and len(shifted_csv.report.flags) == 4
        and len(shifted_xlsx.report.rejected) == 2
        and re.search(r"^DATA_PATH=sample_weekly_operations\.xlsx\s*$", packaged_cfg, re.MULTILINE) is not None
        and re.search(r"^DATA_PATH=sample_weekly_operations\.csv\s*$", repo_cfg, re.MULTILINE) is not None
        and fake_phone in packaged_readme and SUPPORT_PHONE_PLACEHOLDER not in packaged_readme
        and "Sunday" in non_sunday_msg and not (tmp / "not_sunday").exists()
        and all(digest_of(p) == before[p] for p in repo_files),
        f"weeks={shifted_csv.report.iso_week}/{shifted_xlsx.report.iso_week} same={same_figures} "
        f"flags={len(shifted_csv.report.flags)} rejected={len(shifted_xlsx.report.rejected)} "
        f"non_sunday={non_sunday_msg!r}",
    )


def _run_excel_checks(
    check: Callable[..., None], tmp: Path, template_xlsx_bytes: bytes, sample_xlsx_bytes: bytes
) -> None:
    """Checks 38-45: Excel (.xlsx) input through the real core loader. Offline, temp files only."""
    from unittest import mock

    import openpyxl

    today = date(2026, 11, 25)
    xdir = tmp / "excel_checks"
    xdir.mkdir()
    full_csv = core.DEFAULT_CSV_PATH

    def input_error(fn) -> str:
        try:
            fn()
        except core.InputError as err:
            return str(err)
        return ""

    def new_book(rows: Sequence[Sequence[object]], title: str = XLSX_SHEET_TITLE):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = title
        ws.append(list(core.CSV_COLUMNS))
        for values in rows:
            ws.append(list(values))
        return wb

    with mock.patch.object(core, "CORE_LOG_PATH", xdir / "core.log"), \
         mock.patch.object(core, "EXCEL_SHEET", None):
        csv_res = core.generate_weekly_report([full_csv], today=today, dry_run=True)
        full_rows = len(core.load_operations([full_csv], today).rows)

        # Check 38: the shipped Excel sample gives the same KPIs as the CSV, to the shilling,
        # holds real Excel dates/numbers, and is not left locked after reading (wb.close()).
        sample_xlsx = xdir / SAMPLE_XLSX_NAME
        sample_xlsx.write_bytes(sample_xlsx_bytes)
        xlsx_res = core.generate_weekly_report([sample_xlsx], today=today, dry_run=True)
        moved = xdir / "renamed_after_read.xlsx"
        try:
            os.replace(sample_xlsx, moved)
            os.replace(moved, sample_xlsx)
            unlocked = True
        except OSError:
            unlocked = False
        probe = openpyxl.load_workbook(sample_xlsx, read_only=True)
        try:
            first_row = next(probe.worksheets[0].iter_rows(min_row=2, max_row=2, values_only=True))
        finally:
            probe.close()
        csv_reasons = [(i.line, i.reason) for i in csv_res.report.rejected]
        xlsx_reasons = [(i.line, i.reason) for i in xlsx_res.report.rejected]
        check(
            "38 Excel sample: KPI JSON identical to the CSV (KES 1,432,656), same rejected rows; file not locked after read",
            xlsx_res.kpi_json == csv_res.kpi_json
            and core.kes_whole(xlsx_res.report.current["FARM"].feed_cost_kes) == Decimal("1432656")
            and xlsx_reasons == csv_reasons and len(xlsx_reasons) == 2
            and isinstance(first_row[0], datetime)
            and isinstance(first_row[8], (int, float)) and not isinstance(first_row[8], bool)
            and unlocked,
            f"same_json={xlsx_res.kpi_json == csv_res.kpi_json} csv={csv_reasons} xlsx={xlsx_reasons} "
            f"types={[type(v).__name__ for v in first_row[:9]]} unlocked={unlocked}",
        )

        # Check 39: native cell types: datetime, date, DD/MM/YYYY text, float noise, Decimal,
        # None notes; a TRUE/FALSE cell and a blank count are rejected like the CSV would be.
        types_path = xdir / "native_types.xlsx"
        wb = new_book([
            [datetime(2026, 11, 16, 6, 30), "WEANER", 240.00000000001, 0, 0, 0, 0, 1,
             232.49999999999997, Decimal("16275.004"), None],
            ["17/11/2026", "grower", 100, 0, 0, 0, 0, 0, 50, 2400, "text date"],
            [date(2026, 11, 18), "GROWER", True, 0, 0, 0, 0, 0, 50, 2400, None],
            [date(2026, 11, 18), "BREEDING", None, 0, 0, 0, 0, 0, 50, 2400, None],
            [None] * 11,  # fully blank row: skipped, never rejected
        ])
        wb.save(types_path)
        rows, rejected = core.load_excel_file(types_path, today)
        by_key = {(r.day, r.section): r for r in rows}
        weaner = by_key.get((date(2026, 11, 16), "WEANER"))
        grower = by_key.get((date(2026, 11, 17), "GROWER"))
        reasons = " | ".join(f"{i.line}:{i.reason}" for i in rejected)
        check(
            "39 Native Excel cells: datetime/date/DD-MM text dates, float noise trimmed, Decimal kept; TRUE and blank rejected",
            len(rows) == 2 and weaner is not None and grower is not None
            and weaner.opening_head == 240 and weaner.feed_kg == Decimal("232.50")
            and weaner.feed_cost_kes == Decimal("16275.00")
            and grower.feed_cost_kes == Decimal("2400.00")
            and len(rejected) == 2
            and "4:opening_head 'TRUE' is not a whole number" in reasons
            and "5:opening_head is blank" in reasons,
            f"rows={rows} rejected={reasons}",
        )

        # Check 40: a formula with no cached result (file written by a script, never saved in
        # Excel) is rejected with a clear reason; a truly blank cell still says "is blank".
        formula_path = xdir / "unsaved_formula.xlsx"
        wb = new_book([
            [date(2026, 11, 16), "WEANER", 240, 0, 0, 0, 0, 0, 80, "=I2*70", None],
            [date(2026, 11, 17), "WEANER", 240, 0, 0, 0, 0, 0, 80, None, None],
        ])
        wb.save(formula_path)
        rows_f, rejected_f = core.load_excel_file(formula_path, today)
        f_reasons = {i.line: i.reason for i in rejected_f}
        check(
            "40 Unsaved formula cell rejected as 'formula with no saved result'; blank cell still 'is blank'",
            not rows_f
            and "feed_cost_kes is a formula with no saved result" in f_reasons.get(2, "")
            and f_reasons.get(3) == "feed_cost_kes is blank"
            and all(i.day is not None for i in rejected_f),
            f"reasons={f_reasons}",
        )

        # Check 41: Excel's '~$' lock file is skipped in a folder scan, refused by name, and
        # blocked from the delivery ZIP.
        lock_dir = xdir / "open_in_excel"
        lock_dir.mkdir()
        shutil.copyfile(sample_xlsx, lock_dir / "farm_records.xlsx")
        (lock_dir / "~$farm_records.xlsx").write_bytes(b"\x00owner-name-bytes")
        locked_load = core.load_operations([lock_dir], today)
        lock_msg = input_error(lambda: core.load_operations([lock_dir / "~$farm_records.xlsx"], today))
        check(
            "41 '~$' Excel lock file skipped in folder runs, refused by name, and blocked from the ZIP",
            locked_load.files_read == 1 and len(locked_load.rows) == full_rows
            and "lock file" in lock_msg and "farm_records.xlsx" in lock_msg
            and _is_forbidden_entry("weekly_digest/~$farm_records.xlsx")
            and _is_forbidden_entry(".~lock.farm_records.xlsx#"),
            f"files={locked_load.files_read} msg={lock_msg!r}",
        )

        # Check 42: a folder mixing CSV (week 46) and .XLSX (week 47, upper-case suffix) merges
        # to the same KPIs as the single CSV; a row copied across formats is a duplicate.
        mixed = xdir / "mixed"
        mixed.mkdir()
        lines = full_csv.read_text(encoding="utf-8-sig").splitlines()
        header, body = lines[0], [ln for ln in lines[1:] if ln.strip()]
        early = [ln for ln in body if ln[:10] < "2026-11-16"]
        late = [ln for ln in body if ln[:10] >= "2026-11-16"]
        (mixed / "a_week46.csv").write_text("\n".join([header] + early) + "\n", encoding="utf-8")
        late_csv = xdir / "late_part.csv"
        late_csv.write_text("\n".join([header] + late) + "\n", encoding="utf-8")
        write_sample_xlsx(late_csv, mixed / "b_week47.XLSX")
        mixed_res = core.generate_weekly_report([mixed], today=today, dry_run=True)
        (xdir / "dup_extra.csv").write_text(header + "\n" + late[0] + "\n", encoding="utf-8")
        dup_load = core.load_operations([mixed, xdir / "dup_extra.csv"], today)
        dup_text = " | ".join(i.reason for i in dup_load.duplicates)
        check(
            "42 Mixed CSV + .XLSX folder merges to identical KPI JSON; a row repeated across formats is excluded",
            mixed_res.kpi_json == csv_res.kpi_json and mixed_res.report.files_read == 2
            and len(dup_load.duplicates) == 2 and "b_week47.XLSX" in dup_text and "dup_extra.csv" in dup_text,
            f"files={mixed_res.report.files_read} same={mixed_res.kpi_json == csv_res.kpi_json} dups={dup_text}",
        )

        # Check 43: missing, corrupt, old .xls (by name, in a folder, or renamed .xlsx) and
        # password-protected workbooks all stop with plain-English InputError messages.
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504
        (xdir / "corrupt.xlsx").write_bytes(b"PK\x03\x04 half downloaded")
        (xdir / "old.xls").write_bytes(ole)
        (xdir / "renamed_old.xlsx").write_bytes(ole)
        (xdir / "locked_pw.xlsx").write_bytes(ole + "EncryptionInfo".encode("utf-16-le") + b"\x00" * 64)
        xls_dir = xdir / "with_xls"
        xls_dir.mkdir()
        shutil.copyfile(sample_xlsx, xls_dir / "new.xlsx")
        shutil.copyfile(xdir / "old.xls", xls_dir / "old.xls")
        msgs = {
            "missing": input_error(lambda: core.load_operations([xdir / "nope.xlsx"], today)),
            "corrupt": input_error(lambda: core.load_operations([xdir / "corrupt.xlsx"], today)),
            "xls": input_error(lambda: core.load_operations([xdir / "old.xls"], today)),
            "xls_dir": input_error(lambda: core.load_operations([xls_dir], today)),
            "renamed": input_error(lambda: core.load_operations([xdir / "renamed_old.xlsx"], today)),
            "password": input_error(lambda: core.load_operations([xdir / "locked_pw.xlsx"], today)),
        }
        check(
            "43 Missing, corrupt, .xls (direct, in folder, renamed) and password-protected workbooks give clear errors",
            "not found" in msgs["missing"]
            and "damaged" in msgs["corrupt"]
            and "Save As" in msgs["xls"] and "old.xls" in msgs["xls"]
            and "old.xls" in msgs["xls_dir"] and "Save As" in msgs["xls_dir"]
            and "older Excel format" in msgs["renamed"]
            and "password-protected" in msgs["password"],
            f"msgs={msgs}",
        )

        # Check 44: sheet choice: blank = first worksheet, EXCEL_SHEET picks a tab (any case),
        # a missing tab lists the real ones; config.env wiring applies and restores the setting.
        multi = xdir / "multi_sheet.xlsx"
        wb = openpyxl.load_workbook(sample_xlsx)
        notes_ws = wb.create_sheet("Read Me", 0)
        notes_ws.append(["Type the daily records on the 'Daily Records' tab."])
        wb.save(multi)
        wb.close()
        first_msg = input_error(lambda: core.load_excel_file(multi, today))
        rows_named, _rej = core.load_excel_file(multi, today, sheet_name="daily records")
        missing_tab = input_error(lambda: core.load_excel_file(multi, today, sheet_name="Weekly"))
        cfg_path = xdir / "sheet_config.env"
        cfg_path.write_text("DATA_PATH=multi_sheet.xlsx\nEXCEL_SHEET=Daily Records\n", encoding="utf-8")
        cfg = digest.load_and_validate_config(cfg_path, require_secrets=False)
        with digest.apply_core_config(cfg):
            inside = core.EXCEL_SHEET
            cfg_res = core.generate_weekly_report(cfg.data_paths, today=today, dry_run=True)
        bad_cfg = xdir / "bad_sheet_config.env"
        bad_cfg.write_text("DATA_PATH=multi_sheet.xlsx\nEXCEL_SHEET=Q1/Q2\n", encoding="utf-8")
        bad_cfg_msg = ""
        try:
            digest.load_and_validate_config(bad_cfg, require_secrets=False)
        except digest.ConfigError as err:
            bad_cfg_msg = str(err)
        check(
            "44 Sheet choice: first sheet by default, EXCEL_SHEET any case, missing tab lists tabs; config applied then restored",
            "missing required column" in first_msg
            and len(rows_named) == full_rows
            and "'Read Me'" in missing_tab and "'Daily Records'" in missing_tab
            and cfg.excel_sheet == "Daily Records" and not cfg.warnings
            and inside == "Daily Records" and core.EXCEL_SHEET is None
            and cfg_res.kpi_json == csv_res.kpi_json
            and "EXCEL_SHEET" in bad_cfg_msg,
            f"first={first_msg!r} missing={missing_tab!r} cfg={cfg.excel_sheet!r}/{cfg.warnings} bad={bad_cfg_msg!r}",
        )

        # Check 45: the blank .xlsx template loads through the real loader with the exact
        # header; the secret scan reads inside workbooks (key found) and flags a fake .xlsx.
        template_xlsx = xdir / TEMPLATE_XLSX_NAME
        template_xlsx.write_bytes(template_xlsx_bytes)
        t_rows, t_rejected = core.load_excel_file(template_xlsx, today)
        probe = openpyxl.load_workbook(template_xlsx, read_only=True)
        try:
            t_header = next(probe.worksheets[0].iter_rows(max_row=1, values_only=True))
        finally:
            probe.close()
        fake_key = "sk-ant-" + "api03-" + "Q" * 40
        leaky_xlsx = xdir / "leaky.xlsx"
        wb = new_book([[date(2026, 11, 16), "WEANER", 1, 0, 0, 0, 0, 0, 1, 70, f"key {fake_key}"]])
        wb.save(leaky_xlsx)
        not_xlsx = xdir / "not_really.xlsx"
        not_xlsx.write_bytes(b"plain text pretending to be a workbook")
        scan_clean = _scan_for_secrets([template_xlsx, sample_xlsx], [])
        scan_leaky = _scan_for_secrets([leaky_xlsx, not_xlsx], [])
        check(
            "45 Blank .xlsx template loads cleanly with core.CSV_COLUMNS; secret scan reads inside .xlsx files",
            t_rows == [] and t_rejected == [] and tuple(t_header) == core.CSV_COLUMNS
            and scan_clean == []
            and any(p.startswith("leaky.xlsx: contains a real-looking") for p in scan_leaky)
            and any(p.startswith("not_really.xlsx: is not a valid") for p in scan_leaky)
            and not any(fake_key in p for p in scan_leaky),
            f"rows={t_rows} rejected={t_rejected} header={t_header} clean={scan_clean} leaky={scan_leaky}",
        )


def run_self_test() -> int:
    from unittest import mock

    # Run the full Day 32 + Day 33 suite first and count every [PASS]/[FAIL] line
    counter = digest._CountingStream(sys.stdout)
    with contextlib.redirect_stdout(counter):
        upstream_rc = digest.run_self_test()
    upstream_total = counter.passed + counter.failed

    print("\n" + "=" * 72)
    print("   WEEK 7 DAY 34 DELIVERY PACKAGER CHECKS (zero real API/SMTP calls)")
    print("=" * 72)
    results: List[bool] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append(bool(ok))
        print(f"[PASS] {name}" if ok else f"[FAIL] {name} :: {detail}")

    # Same hard guards as the digest suite: a real SMTP or Anthropic connection here is a failure
    import smtplib

    no_network = mock.patch.multiple(
        smtplib,
        SMTP_SSL=mock.Mock(side_effect=AssertionError("real SMTP_SSL opened in packager self-test")),
        SMTP=mock.Mock(side_effect=AssertionError("real SMTP opened in packager self-test")),
    )
    no_anthropic = mock.patch.object(
        core.anthropic, "Anthropic", side_effect=AssertionError("real Anthropic client in packager self-test")
    )
    with no_network, no_anthropic:
        _run_packager_checks(check, mock)

    total = len(results)
    passed = sum(results)
    grand_total, grand_passed = upstream_total + total, counter.passed + passed
    print("=" * 72)
    # Fail explicitly if either upstream or packager ran 0 checks or had any failure
    if upstream_rc != 0 or upstream_total == 0 or counter.failed != 0 or total == 0 or passed != total:
        print(
            f"   FAILED: upstream {counter.passed}/{upstream_total} (rc={upstream_rc}), "
            f"packager {passed}/{total}, total {grand_passed}/{grand_total}"
        )
        print("=" * 72)
        return 1
    print(
        f"   ALL {grand_total} CHECKS PASSED ({upstream_total} core+digest + {total} packager = "
        f"{grand_passed}/{grand_total})"
    )
    print("=" * 72)
    return 0


# --------------------------------------------------------------------------- #
# CLI Entrypoint
# --------------------------------------------------------------------------- #
def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Week 7 Day 34: Build a clean, secret-free client delivery folder and ZIP."
    )
    parser.add_argument(
        "--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR,
        help="Destination folder for the delivery bundle and ZIP (default: week7/delivery_build).",
    )
    parser.add_argument(
        "--walkthrough", type=Path, default=None,
        help="Optional path to walkthrough video (e.g. walkthrough.mp4) to place at bundle root.",
    )
    parser.add_argument(
        "--invoice", type=Path, default=None,
        help="Optional path to invoice PDF (e.g. invoice.pdf) to place at bundle root.",
    )
    parser.add_argument(
        "--sample-week-ending", type=_sunday_arg, default=None, metavar="YYYY-MM-DD",
        help="Move the packaged sample dates by whole weeks so this Sunday ends the latest sample "
             "week (e.g. 2026-11-29). The repo sample is never changed.",
    )
    parser.add_argument(
        "--support-phone", default=None,
        help="Support phone/WhatsApp to print in the packaged README (repo copy keeps the placeholder).",
    )
    parser.add_argument(
        "--support-email", default=None,
        help="Support email to print in the packaged README (repo copy keeps the placeholder).",
    )
    parser.add_argument(
        "--self-test", action="store_true",
        help="Run every core+digest check plus the packaging checks (zero real API/SMTP calls).",
    )
    return parser.parse_args(argv)


def _sunday_arg(text: str) -> date:
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
        sample_shift_days(day)
    except ValueError as err:
        raise argparse.ArgumentTypeError(
            str(err) if "Sunday" in str(err) else "use YYYY-MM-DD, for example 2026-11-29"
        ) from None
    return day


def main(argv: Optional[Sequence[str]] = None) -> int:
    core.make_console_unicode_safe()
    args = parse_args(argv)

    if args.self_test:
        return run_self_test()

    try:
        bundle = build_delivery_package(
            source_dir=BASE_DIR,
            output_dir=args.output_dir.expanduser().resolve(),
            walkthrough_path=args.walkthrough,
            invoice_path=args.invoice,
            sample_week_ending=args.sample_week_ending,
            support_phone=args.support_phone,
            support_email=args.support_email,
        )
    except (FileNotFoundError, ValueError, OSError, RuntimeError) as err:
        print(f"[ERROR] {err}")
        return 1

    if bundle.zip_fallback_used:
        print("[WARN] The usual ZIP name was locked (open in File Explorer or a mail draft?).")
        print("       Saved a timestamped copy instead; send the file listed below.")
    print(f"[PACKAGED] Delivery folder : {bundle.bundle_dir}")
    print(f"[PACKAGED] Delivery ZIP    : {bundle.zip_path}")
    week_end = args.sample_week_ending or SAMPLE_BASE_WEEK_ENDING
    print(
        f"[PACKAGED] Sample data     : {(week_end - timedelta(days=13)).isoformat()} to "
        f"{week_end.isoformat()} (latest week {week_end.isocalendar()[0]}-W{week_end.isocalendar()[1]:02d}); "
        f"config.env.example reads {PACKAGED_DATA_PATH}"
    )
    print(f"[PACKAGED] Files included  : {len(bundle.packaged_files)}")
    for entry in bundle.packaged_files:
        print(f"  - {entry}")
    return 0


if __name__ == "__main__":
    sys.exit(main())