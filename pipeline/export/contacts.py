import gzip
import html
import json
import re
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from urllib.parse import unquote

import pandas as pd

from pipeline.common.cli import contacts_parser
from pipeline.common.paths import CRAWL_DIR, EXPORT_DIR, REPO_ROOT

FIRMS_MASTER = EXPORT_DIR / "firms_master.csv"
CONTACTS_NAME = "contacts_2026-11-19"
PROGRESS_EVERY = 2000
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
MAILTO = re.compile(r"mailto:([^\"'?>\s]+)", re.I)
CLOUDFLARE = re.compile(r"data-cfemail=\"([0-9a-fA-F]+)\"")
TEL = re.compile(r"href=[\"']tel:([^\"']+)", re.I)
PHONE = re.compile(
    r"(?<![\w.])(?:(?:\+|00)\s?39[\s.\-/]?)?\(?(?:0\d{1,3}|3\d{2}|80[03])\)?(?:[\s.\-/]?\d{2,4}){2,4}(?![\w])"
)
FOREIGN = re.compile(r"(?<![\w+])(?:\+|00)\s?(?!39)[1-9]\d{0,2}(?:[\s.\-/()]{1,3}\d{1,5}){1,6}(?![\w])")
KIND_ORDER = {"landline": 0, "mobile": 1, "tollfree": 2, "foreign": 3}
NOT_PHONE_BEFORE = re.compile(
    r"(iva|fiscale|c\.\s?f|cf|rea|capitale|cap\.?|cciaa|registro|reg\.|n\.\s?iscr|codice|sdi)\W{0,12}$", re.I
)
FAX_BEFORE = re.compile(r"fax\W{0,12}$", re.I)
JUNK = re.compile(r"<(script|style|svg)\b.*?</\1\s*>|data:[^\"')\s]+|\S{300,}", re.I | re.S)
BAD_EMAIL_END = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".ico")
BAD_EMAIL_PARTS = (
    "sentry",
    "wixpress",
    "example.",
    "domain.",
    "dominio.",
    "yourdomain",
    "email.com",
    "@2x",
    "@3x",
    "nome@",
)
PEC_DOMAINS = ("pec.", ".pec", "legalmail.it", "postecert.it", "arubapec.it", "sicurezzapostale.it", "pecimprese.it")


def cloudflare_email(encoded: str) -> str:
    key = int(encoded[:2], 16)
    return "".join(chr(int(encoded[i : i + 2], 16) ^ key) for i in range(2, len(encoded), 2))


def clean_email(raw: str) -> str | None:
    email = unquote(raw).strip().strip(".").lower()
    if not EMAIL.fullmatch(email) or email.endswith(BAD_EMAIL_END) or any(part in email for part in BAD_EMAIL_PARTS):
        return None
    return email


def is_pec(email: str) -> bool:
    host = email.split("@")[1]
    return any(part in host for part in PEC_DOMAINS)


def italian(national: str, marked: bool) -> str | None:
    if national.startswith("0") and (8 <= len(national) <= 11 or (marked and 6 <= len(national) <= 7)):
        return "landline"
    if national.startswith("3") and len(national) in (9, 10):
        return "mobile"
    if national.startswith(("800", "803")) and len(national) == 9:
        return "tollfree"
    return None


def phone_key(raw: str, marked: bool = False) -> tuple[str, str] | None:
    raw = raw.strip()
    digits = re.sub(r"\D", "", raw)
    prefixed = raw.startswith("+") or digits.startswith("00")
    if prefixed:
        digits = digits[2:] if digits.startswith("00") else digits
        if not digits.startswith("39"):
            return (f"+{digits}", "foreign") if 8 <= len(digits) <= 15 else None
        digits = digits[2:]
    elif digits.startswith("39") and len(digits) > 11:
        digits = digits[2:]
    kind = italian(digits, marked)
    return (f"+39 {digits}", kind) if kind else None


def page_emails(page_html: str) -> Counter:
    found = Counter()
    for raw in MAILTO.findall(page_html):
        for part in raw.split(","):
            if email := clean_email(part):
                found[email] += 3
    for encoded in CLOUDFLARE.findall(page_html):
        if email := clean_email(cloudflare_email(encoded)):
            found[email] += 3
    for raw in EMAIL.findall(html.unescape(JUNK.sub(" ", page_html))):
        if email := clean_email(raw):
            found[email] += 1
    return found


def page_phones(page_html: str, text: str, ids: set[str]) -> tuple[Counter, dict[str, str], set[str]]:
    found, kinds, fax = Counter(), {}, set()

    def add(key: tuple[str, str] | None, points: int, before: str = "") -> None:
        if not key:
            return
        found[key[0]] += points
        kinds[key[0]] = key[1]
        if FAX_BEFORE.search(before):
            fax.add(key[0])

    for raw in TEL.findall(page_html):
        add(phone_key(unquote(raw), marked=True), 3)
    for match in FOREIGN.finditer(text):
        before = text[max(0, match.start() - 30) : match.start()]
        if not NOT_PHONE_BEFORE.search(before):
            add(phone_key(match.group()), 1, before)
    text = FOREIGN.sub(" ", text)
    for match in PHONE.finditer(text):
        before = text[max(0, match.start() - 30) : match.start()]
        key = phone_key(match.group())
        bare = re.sub(r"\D", "", match.group())
        if not key or bare in ids or NOT_PHONE_BEFORE.search(before):
            continue
        if len(bare) == 11 and bare == match.group().strip():
            continue
        add(key, 1, before)
    return found, kinds, fax


def ranked_emails(found: Counter, domain: str) -> list[str]:
    root = domain.removeprefix("www.").split(".")[-2] if "." in domain else domain
    return sorted(found, key=lambda email: (is_pec(email), root not in email.split("@")[1], -found[email], email))


def ranked_phones(found: Counter, kinds: dict[str, str], fax: set[str]) -> list[str]:
    usable = [phone for phone in found if phone not in fax]
    return sorted(usable, key=lambda phone: (kinds[phone] == "foreign", -found[phone], KIND_ORDER[kinds[phone]], phone))


def firm_contacts(firm: dict) -> dict:
    path = CRAWL_DIR / firm["batch"] / f"{firm['domain']}.json.gz"
    record = {"firm_id": firm["firm_id"], "crawl_file": path.exists()}
    if not path.exists():
        return record
    with gzip.open(path, "rt") as handle:
        site = json.load(handle)
    emails, phones, kinds, fax = Counter(), Counter(), {}, set()
    ids = {firm["p_iva"], firm["codice_fiscale"]} - {""}
    for page in site.get("pages", []):
        page_html, text = page.get("html") or "", page.get("text") or ""
        emails.update(page_emails(page_html))
        found, page_kinds, page_fax = page_phones(page_html, text, ids)
        phones.update(found)
        kinds |= page_kinds
        fax |= page_fax
    email_list = ranked_emails(emails, firm["domain"])
    phone_list = ranked_phones(phones, kinds, fax)
    plain = [email for email in email_list if not is_pec(email)]
    main_phone = phone_list[0] if phone_list and kinds[phone_list[0]] != "foreign" else ""
    return record | {
        "email": plain[0] if plain else "",
        "email_pec": next((email for email in email_list if is_pec(email)), ""),
        "other_emails": "; ".join(plain[1:6]),
        "phone": main_phone,
        "phone_type": kinds.get(main_phone, ""),
        "other_phones": "; ".join([phone for phone in phone_list if phone != main_phone][:5]),
    }


def main(argv: list[str] | None = None) -> None:
    args = contacts_parser().parse_args(argv)
    started = time.time()
    print("step 1/3: reading the firm list", flush=True)
    columns = ["firm_id", "bvd_id", "domain", "batch", "p_iva", "codice_fiscale", "phone"]
    firms = pd.read_csv(FIRMS_MASTER, dtype=str, keep_default_na=False, usecols=columns)
    firms = firms[firms.firm_id != ""].sort_values("firm_id")
    total = len(firms)
    print(f"step 2/3: searching the saved pages of {total:,} firms with {args.workers} processes", flush=True)
    rows = []
    with ProcessPoolExecutor(args.workers) as pool:
        for done, row in enumerate(pool.map(firm_contacts, firms.to_dict("records"), chunksize=50), 1):
            rows.append(row)
            if done % PROGRESS_EVERY == 0 or done == total:
                elapsed = time.time() - started
                left = elapsed / done * (total - done)
                print(
                    f"  {done:,}/{total:,} ({done / total:.0%}), {elapsed / 60:.1f} min, ~{left / 60:.1f} min left",
                    flush=True,
                )
    print("step 3/3: writing the table", flush=True)
    table = firms[["firm_id", "bvd_id", "domain"]].merge(pd.DataFrame(rows), on="firm_id", validate="1:1")
    table["orbis_phone_missing"] = firms.phone.eq("").to_numpy()
    output = EXPORT_DIR / f"{args.name or CONTACTS_NAME}.csv"
    table.to_csv(output, index=False)
    print(f"{total:,} firms; crawl file found for {table.crawl_file.sum():,}")
    for column in ["email", "email_pec", "phone"]:
        print(f"  {column}: {(table[column].fillna('') != '').sum():,}")
    print("  main phone type: " + ", ".join(f"{k} {v:,}" for k, v in table.phone_type.value_counts().items() if k))
    gap = table.orbis_phone_missing
    filled = gap & table.phone.fillna("").ne("")
    print(f"  Orbis phone missing: {gap.sum():,}, of which a phone was found on the site: {filled.sum():,}")
    print(f"-> {output.relative_to(REPO_ROOT)} ({(time.time() - started) / 60:.1f} min)")


if __name__ == "__main__":
    main()
