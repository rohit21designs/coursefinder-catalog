"""Official affiliate product feed importer for CourseFinder (Coursera, Udemy, etc.).

Reads CSV or XML affiliate product feeds manually placed in `feeds/` (for example,
`feeds/coursera.csv` or `feeds/udemy.xml`). Never scrapes Coursera or Udemy web pages or APIs.

To customize column/XML tag names once your affiliate network approves your account
(e.g., Impact, Rakuten, CJ Affiliate, Awin, Partnerize), edit `PLATFORM_FIELD_MAPPINGS`
and `DEFAULT_FIELD_MAPPING` below.
"""

from __future__ import annotations

import csv
import hashlib
import html as html_lib
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Easy-to-adjust field mapping configuration per platform / affiliate network
# ---------------------------------------------------------------------------
# Each target field maps to an ordered tuple of candidate CSV headers or XML tag names.
# Matching is case-insensitive and strips spaces/underscores/hyphens automatically.
DEFAULT_FIELD_MAPPING: Dict[str, Tuple[str, ...]] = {
  "title": ("title", "course_title", "course_name", "name", "product_name", "program_name"),
  "provider": ("provider", "partner", "university", "instructor", "institute_name", "author", "brand", "merchant_name"),
  "platform": ("platform", "platform_name", "advertiser_name", "network_name"),
  "category": ("category", "subject", "domain", "google_product_category", "product_type"),
  "price": ("price", "sale_price", "cost", "fee", "fee_amount", "retail_price"),
  "currency": ("currency", "price_currency", "currency_code"),
  "duration": ("duration", "duration_label", "length", "estimated_time", "time_required"),
  "description": ("description", "short_description", "summary", "course_description"),
  "image_url": ("image_url", "image", "image_link", "thumbnail_url", "thumbnail", "photo_url"),
  "source_url": (
    "source_url",
    "affiliate_link",
    "tracking_link",
    "tracking_url",
    "click_url",
    "buy_url",
    "deep_link",
    "url",
    "link",
  ),
}

PLATFORM_FIELD_MAPPINGS: Dict[str, Dict[str, Tuple[str, ...]]] = {
  "coursera": {
    "title": ("course_name", "name", "title", "product_name", "program_name"),
    "provider": ("partner", "university", "institution", "provider", "author"),
    "category": ("domain", "subdomain", "category", "subject"),
    "price": ("price", "sale_price", "subscription_price", "fee"),
    "currency": ("currency", "currency_code"),
    "duration": ("duration", "workload", "estimated_time", "time_to_complete"),
    "description": ("description", "short_description", "summary"),
    "image_url": ("image_url", "photo_url", "thumbnail_url", "image_link", "image"),
    "source_url": ("affiliate_link", "tracking_url", "tracking_link", "click_url", "url", "link"),
  },
  "udemy": {
    "title": ("title", "course_title", "product_name", "name"),
    "provider": ("instructor", "visible_instructors", "author", "provider", "brand"),
    "category": ("category", "primary_category", "subcategory", "topic"),
    "price": ("price", "sale_price", "list_price", "price_detail"),
    "currency": ("currency", "currency_code"),
    "duration": ("content_info", "duration", "estimated_content_length", "length"),
    "description": ("headline", "description", "short_description", "summary"),
    "image_url": ("image_480x270", "image_url", "image_link", "thumbnail_url", "image"),
    "source_url": ("affiliate_link", "tracking_url", "click_url", "buy_url", "url", "link"),
  },
}

MAX_DESCRIPTION_CHARS = 300


def _clean_text(value: Optional[str]) -> str:
  return re.sub(r"\s+", " ", html_lib.unescape(value or "")).strip()


def _truncate_description(text: Optional[str], max_chars: int = MAX_DESCRIPTION_CHARS) -> Optional[str]:
  cleaned = _clean_text(text)
  if not cleaned:
    return None
  if len(cleaned) <= max_chars:
    return cleaned
  clipped = cleaned[: max_chars - 3].rsplit(" ", 1)[0].strip()
  return (clipped or cleaned[: max_chars - 3]).rstrip(" ,.;:") + "..."


def _norm_key(key: str) -> str:
  return re.sub(r"[^a-z0-9]+", "", key.lower())


def _pick_field(row: Dict[str, str], candidates: Tuple[str, ...]) -> Optional[str]:
  normalized_row = {_norm_key(k): v for k, v in row.items() if k}
  for cand in candidates:
    val = normalized_row.get(_norm_key(cand))
    if val is not None and _clean_text(val):
      return _clean_text(val)
  return None


def _normalize_category(raw_category: Optional[str], title: str) -> str:
  hay = f"{raw_category or ''} {title}".lower()
  if any(k in hay for k in ("digital marketing", "seo", "sem", "google ads", "social media marketing")):
    return "DIGITAL_MARKETING"
  if any(k in hay for k in ("cyber", "security", "ethical hacking", "network security", "penetration", "cyberark")):
    return "CYBERSECURITY"
  if any(k in hay for k in ("aws", "azure", "gcp", "google cloud", "cloud", "devops", "kubernetes", "docker")):
    return "CLOUD_COMPUTING"
  if any(k in hay for k in ("data science", "data analytics", "big data", "power bi", "tableau", "sql", "sas")):
    return "DATA_SCIENCE"
  if any(k in hay for k in ("artificial intelligence", "machine learning", "deep learning", "generative ai", "llm", "nlp")):
    return "ARTIFICIAL_INTELLIGENCE"
  if any(k in hay for k in ("ui/ux", "ui ux", "figma", "graphic design", "ux design", "web design", "design")):
    return "DESIGN"
  if any(k in hay for k in ("sap", "finance", "accounting", "business", "management", "pmp", "scrum", "excel")):
    return "BUSINESS_FINANCE"
  return "PROGRAMMING"


def _parse_price(raw_price: Optional[str], raw_currency: Optional[str]) -> Tuple[Optional[int], str]:
  currency = (_clean_text(raw_currency).upper() or "INR")
  if not raw_price:
    return None, currency
  low = raw_price.lower()
  if low == "free" or low == "0" or low == "0.00":
    return 0, currency
  if currency == "INR":
    if "usd" in low or "$" in raw_price:
      currency = "USD"
    elif "eur" in low or "€" in raw_price:
      currency = "EUR"
    elif "gbp" in low or "£" in raw_price:
      currency = "GBP"
  num_m = re.search(r"(\d+(?:[.,]\d{1,2})?)", raw_price.replace(",", ""))
  if not num_m:
    return None, currency
  try:
    amount = int(round(float(num_m.group(1))))
    return amount, currency
  except ValueError:
    return None, currency


def _parse_duration(raw_duration: Optional[str]) -> Tuple[Optional[int], Optional[str]]:
  cleaned = _clean_text(raw_duration)
  if not cleaned:
    return None, None
  m = re.search(r"(\d+(?:\.\d+)?)\s*(?:[-–to]+\s*(\d+(?:\.\d+)?)\s*)?(months?|weeks?|hours?|hrs?|days?)", cleaned, re.IGNORECASE)
  if not m:
    return None, cleaned[:60]
  first = float(m.group(1))
  second = float(m.group(2)) if m.group(2) else first
  mid = (first + second) / 2.0
  unit = m.group(3).lower()
  if "month" in unit:
    return max(1, round(mid * 4)), cleaned[:60]
  if "week" in unit:
    return max(1, round(mid)), cleaned[:60]
  if "day" in unit:
    return max(1, round(mid / 7.0)), cleaned[:60]
  return max(1, round(mid / 10.0)), cleaned[:60]


def _infer_platform_from_filename(path: Path) -> str:
  stem = path.stem.lower()
  if "coursera" in stem:
    return "Coursera"
  if "udemy" in stem:
    return "Udemy"
  if "edx" in stem:
    return "edX"
  return path.stem.replace("_", " ").replace("-", " ").title()


def _read_csv_rows(path: Path) -> Iterable[Dict[str, str]]:
  with path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as f:
    reader = csv.DictReader(f)
    for row in reader:
      yield {str(k): str(v or "") for k, v in row.items() if k is not None}


def _read_xml_rows(path: Path) -> Iterable[Dict[str, str]]:
  tree = ET.parse(path)
  root = tree.getroot()
  # Support standard affiliate feeds (<product>, <item>, <course>, <row>, <entry>, <record>)
  item_tags = {"product", "item", "course", "row", "entry", "record"}
  candidates = [elem for elem in root.iter() if elem.tag.split("}")[-1].lower() in item_tags]
  if not candidates:
    candidates = list(root)
  for elem in candidates:
    row: Dict[str, str] = {}
    for k, v in elem.attrib.items():
      row[k] = v
    for child in elem:
      tag = child.tag.split("}")[-1]
      if child.text and child.text.strip():
        row[tag] = child.text.strip()
    if row:
      yield row


def _map_row_to_course(
  row: Dict[str, str],
  platform_key: str,
  default_platform: str,
  checked_date: str,
) -> Optional[Dict[str, Any]]:
  mapping = dict(DEFAULT_FIELD_MAPPING)
  if platform_key in PLATFORM_FIELD_MAPPINGS:
    mapping.update(PLATFORM_FIELD_MAPPINGS[platform_key])

  title = _pick_field(row, mapping["title"])
  source_url = _pick_field(row, mapping["source_url"])
  if not title or not source_url or not source_url.startswith(("http://", "https://")):
    return None

  platform_name = _pick_field(row, mapping["platform"]) or default_platform
  provider = _pick_field(row, mapping["provider"]) or platform_name
  raw_category = _pick_field(row, mapping["category"])
  raw_price = _pick_field(row, mapping["price"])
  raw_currency = _pick_field(row, mapping["currency"])
  raw_duration = _pick_field(row, mapping["duration"])
  raw_description = _pick_field(row, mapping["description"])
  image_url = _pick_field(row, mapping["image_url"])
  if image_url and not image_url.startswith(("http://", "https://")):
    image_url = None

  price_val, currency = _parse_price(raw_price, raw_currency)
  duration_weeks, duration_label = _parse_duration(raw_duration)
  digest = hashlib.sha1(f"{platform_name}:{source_url}".encode("utf-8")).hexdigest()[:10]
  slug_platform = re.sub(r"[^a-z0-9]+", "-", platform_name.lower()).strip("-") or "feed"

  return {
    "id": f"feed-{slug_platform}-{digest}",
    "title": title[:160],
    "instituteName": provider,
    "platformName": platform_name,
    "category": _normalize_category(raw_category, title),
    "location": "Online",
    "learningMode": "ONLINE",
    "feeAmountInr": price_val if currency == "INR" else None,
    "price": price_val,
    "currency": currency,
    "durationWeeks": duration_weeks,
    "durationLabel": duration_label,
    "description": _truncate_description(raw_description),
    "imageUrl": image_url,
    "syllabus": [],
    "certificationDetails": "NOT_STATED",
    "placementAssistance": "NOT_STATED",
    "placementDetails": None,
    "contact": {
      "address": None,
      "phone": None,
      "email": None,
      "officialUrl": None,
    },
    "sourceUrl": source_url,
    "lastVerifiedDate": checked_date,
    "verificationStatus": "PROVIDER_FEED",
    "googlePlaceId": None,
    "googleMapsUrl": None,
    "verifiedRating": None,
    "isFeatured": False,
  }


def load_affiliate_feeds(feeds_dir: Path, checked_date: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Dict[str, int], List[Dict[str, Any]]]:
  """Loads all CSV/XML affiliate feeds from `feeds_dir`.

  Returns `(courses, counts_per_feed_source, failed_feeds)`.
  Skips cleanly and logs when `feeds_dir` does not exist or contains no feeds.
  """
  if checked_date is None:
    checked_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

  if not feeds_dir.exists() or not feeds_dir.is_dir():
    print(f"[FEEDS] Directory not found ({feeds_dir}); skipping affiliate feeds cleanly.")
    return [], {}, []

  feed_files = sorted(
    [p for p in feeds_dir.iterdir() if p.is_file() and p.suffix.lower() in (".csv", ".xml")]
  )
  if not feed_files:
    print(f"[FEEDS] No CSV/XML affiliate feeds found in {feeds_dir}; skipping cleanly.")
    return [], {}, []

  imported: List[Dict[str, Any]] = []
  counts_per_source: Dict[str, int] = {}
  failed: List[Dict[str, Any]] = []

  for feed_path in feed_files:
    default_platform = _infer_platform_from_filename(feed_path)
    platform_key = feed_path.stem.lower()
    if "coursera" in platform_key:
      platform_key = "coursera"
    elif "udemy" in platform_key:
      platform_key = "udemy"

    try:
      rows = _read_csv_rows(feed_path) if feed_path.suffix.lower() == ".csv" else _read_xml_rows(feed_path)
      file_courses: List[Dict[str, Any]] = []
      for row in rows:
        mapped = _map_row_to_course(row, platform_key, default_platform, checked_date)
        if mapped is not None:
          file_courses.append(mapped)
      imported.extend(file_courses)
      counts_per_source[f"Feed: {default_platform}"] = counts_per_source.get(f"Feed: {default_platform}", 0) + len(file_courses)
      print(f"[FEEDS] Loaded {len(file_courses)} courses from {feed_path.name} ({default_platform})")
    except Exception as exc:
      msg = f"{type(exc).__name__}: {exc}"
      print(f"[FEEDS] ERROR reading {feed_path.name}: {msg}")
      failed.append(
        {
          "source": f"Feed: {feed_path.name}",
          "url": str(feed_path),
          "httpStatus": None,
          "error": msg,
        }
      )

  return imported, counts_per_source, failed


def merge_feeds_into_catalog(feeds_dir: Path, docs_dir: Path) -> None:
  """Standalone helper: merges `feeds/*.csv|xml` into existing `docs/courses.json` & `docs/crawl_report.json`."""
  courses_path = docs_dir / "courses.json"
  report_path = docs_dir / "crawl_report.json"

  existing_payload: Dict[str, Any] = {}
  existing_courses: List[Dict[str, Any]] = []
  if courses_path.exists():
    existing_payload = json.loads(courses_path.read_text(encoding="utf-8"))
    existing_courses = existing_payload.get("courses", [])

  # Remove stale feed courses before re-importing current feeds
  crawled_only = [c for c in existing_courses if c.get("verificationStatus") != "PROVIDER_FEED"]
  feed_courses, feed_counts, failed_feeds = load_affiliate_feeds(feeds_dir)

  merged = _dedupe_courses(crawled_only + feed_courses)
  locations = ["All Locations"] + sorted({str(c["location"]) for c in merged if c.get("location")})

  payload = {
    "schemaVersion": existing_payload.get("schemaVersion", 1),
    "generatedAt": datetime.now(timezone.utc).isoformat(),
    "sourcePolicy": existing_payload.get(
      "sourcePolicy",
      "Permitted public catalogs, sitemaps, and official affiliate feeds; missing fields are null.",
    ),
    "locations": locations,
    "courses": merged,
  }
  docs_dir.mkdir(parents=True, exist_ok=True)
  courses_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

  if report_path.exists():
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["totalCourses"] = len(merged)
    report["feedCourses"] = len(feed_courses)
    cps = report.get("coursesPerSource", {})
    for k, v in feed_counts.items():
      cps[k] = v
    report["coursesPerSource"] = cps
    if failed_feeds:
      report["failedSources"] = report.get("failedSources", []) + failed_feeds
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def _dedupe_courses(courses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
  seen_urls = set()
  seen_keys = set()
  out: List[Dict[str, Any]] = []
  for c in courses:
    url = str(c.get("sourceUrl") or "").strip().lower()
    norm_title = re.sub(r"[^a-z0-9]+", " ", str(c.get("title", "")).lower()).strip()
    norm_inst = re.sub(r"[^a-z0-9]+", " ", str(c.get("instituteName", "")).lower()).strip()
    key = (norm_title, norm_inst, str(c.get("location") or "").lower())
    if not url or url in seen_urls or key in seen_keys:
      continue
    seen_urls.add(url)
    seen_keys.add(key)
    out.append(c)
  return out


if __name__ == "__main__":
  repo_root = Path(__file__).resolve().parents[1]
  merge_feeds_into_catalog(feeds_dir=repo_root / "feeds", docs_dir=repo_root / "docs")
