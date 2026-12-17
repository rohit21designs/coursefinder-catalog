"""Polite, zero-cost CourseFinder catalog crawler for GitHub Actions & GitHub Pages.

Collects course listings ONLY from official public catalogs, permitted RSS/sitemap feeds,
and robots.txt-verified public institute pages. Never invents missing fees, contacts,
placement claims, or numeric ratings. Outputs `docs/courses.json` matching the Android
CourseFinder `CourseCatalogDto` / `CourseDto` schema.

Usage:
    python3 crawler/crawl.py
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import time
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urlparse

USER_AGENT = "CourseFinderCatalogBot/1.0 (+https://github.com/coursefinder/catalog; polite public course indexer)"
DEFAULT_REQUEST_DELAY_SECONDS = 1.0
MAX_COURSES_PER_INSTITUTE = 8
MAX_NPTEL_COURSES = 40
MAX_EDX_COURSES = 25

TARGET_KEYWORDS = (
  "python",
  "java",
  "aws",
  "data-science",
  "data_science",
  "data science",
  "machine-learning",
  "machine learning",
  "artificial-intelligence",
  "artificial intelligence",
  "cloud",
  "devops",
  "cyber",
  "digital-marketing",
  "digital marketing",
  "sap",
  "ui-ux",
  "ui/ux",
  "dac",
)

EXCLUDED_URL_FRAGMENTS = (
  "/tutorials/",
  "/tutorial/",
  "/blog/",
  "/interview-questions",
  "landing-page",
  "/wp-content/",
)


def clean_space(value: str) -> str:
  return re.sub(r"\s+", " ", html_lib.unescape(value or "")).strip()


class RobotsCompliance:
  """Caches robots.txt rules and enforces per-origin Crawl-delay + polite delays."""

  def __init__(self, user_agent: str = USER_AGENT, min_delay: float = DEFAULT_REQUEST_DELAY_SECONDS) -> None:
    self.user_agent = user_agent
    self.min_delay = min_delay
    self._parsers: Dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}
    self._last_request_at: Dict[str, float] = {}

  def _get_parser(self, url: str) -> Optional[urllib.robotparser.RobotFileParser]:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in self._parsers:
      rp = urllib.robotparser.RobotFileParser()
      rp.set_url(f"{origin}/robots.txt")
      try:
        req = urllib.request.Request(f"{origin}/robots.txt", headers={"User-Agent": self.user_agent})
        with urllib.request.urlopen(req, timeout=10) as resp:
          if resp.status == 200:
            lines = resp.read().decode("utf-8", errors="ignore").splitlines()
            rp.parse(lines)
            self._parsers[origin] = rp
          else:
            self._parsers[origin] = None
      except Exception:
        self._parsers[origin] = None
    return self._parsers[origin]

  def is_allowed(self, url: str) -> bool:
    rp = self._get_parser(url)
    if rp is None:
      return False
    try:
      return rp.can_fetch(self.user_agent, url)
    except Exception:
      return False

  def wait_politely(self, url: str) -> None:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    rp = self._get_parser(url)
    crawl_delay = self.min_delay
    if rp is not None:
      try:
        cd = rp.crawl_delay(self.user_agent)
        if cd is not None and float(cd) > crawl_delay:
          crawl_delay = min(float(cd), 10.0)
      except Exception:
        pass
    last_ts = self._last_request_at.get(origin, 0.0)
    elapsed = time.monotonic() - last_ts
    if elapsed < crawl_delay:
      time.sleep(crawl_delay - elapsed)
    self._last_request_at[origin] = time.monotonic()


def polite_get(url: str, robots: RobotsCompliance, timeout: int = 12) -> Optional[str]:
  if not url.startswith("https://"):
    return None
  if not robots.is_allowed(url):
    print(f"SKIP (robots.txt disallow or unavailable): {url}")
    return None
  robots.wait_politely(url)
  req = urllib.request.Request(
    url,
    headers={
      "User-Agent": USER_AGENT,
      "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8",
    },
  )
  try:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      if resp.status != 200:
        return None
      return resp.read().decode("utf-8", errors="ignore")
  except Exception as exc:
    print(f"WARN (fetch failed for {url}): {exc}")
    return None


class _PageTextParser(HTMLParser):
  SKIP_TAGS = {"script", "style", "noscript", "svg"}

  def __init__(self) -> None:
    super().__init__(convert_charrefs=True)
    self._skip_depth = 0
    self._in_title = False
    self._in_h1 = False
    self._in_heading = False
    self._in_li = False
    self.title_parts: List[str] = []
    self.h1_parts: List[str] = []
    self.headings: List[str] = []
    self.list_items: List[str] = []
    self.meta_description: Optional[str] = None
    self.tel_links: List[str] = []
    self.mailto_links: List[str] = []
    self.text_chunks: List[str] = []
    self._cur_heading: List[str] = []
    self._cur_li: List[str] = []

  def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
    tag_l = tag.lower()
    attr_map = {k.lower(): (v or "") for k, v in attrs}
    if tag_l in self.SKIP_TAGS:
      self._skip_depth += 1
      return
    if tag_l == "meta":
      name = attr_map.get("name", "").lower()
      prop = attr_map.get("property", "").lower()
      if name == "description" or prop == "og:description":
        content = clean_space(attr_map.get("content", ""))
        if content and not self.meta_description:
          self.meta_description = content
      return
    if tag_l == "a":
      href = attr_map.get("href", "").strip()
      if href.lower().startswith("tel:"):
        num = href[4:].strip()
        if num:
          self.tel_links.append(num)
      elif href.lower().startswith("mailto:"):
        mail = href[7:].split("?")[0].strip()
        if "@" in mail:
          self.mailto_links.append(mail)
    if self._skip_depth > 0:
      return
    if tag_l == "title":
      self._in_title = True
    elif tag_l == "h1":
      self._in_h1 = True
    elif tag_l in ("h2", "h3"):
      self._in_heading = True
      self._cur_heading = []
    elif tag_l == "li":
      self._in_li = True
      self._cur_li = []

  def handle_endtag(self, tag: str) -> None:
    tag_l = tag.lower()
    if tag_l in self.SKIP_TAGS:
      if self._skip_depth > 0:
        self._skip_depth -= 1
      return
    if tag_l == "title":
      self._in_title = False
    elif tag_l == "h1":
      self._in_h1 = False
    elif tag_l in ("h2", "h3"):
      self._in_heading = False
      txt = clean_space("".join(self._cur_heading))
      if txt:
        self.headings.append(txt)
      self._cur_heading = []
    elif tag_l == "li":
      self._in_li = False
      txt = clean_space("".join(self._cur_li))
      if txt:
        self.list_items.append(txt)
      self._cur_li = []

  def handle_data(self, data: str) -> None:
    if self._skip_depth > 0:
      return
    if self._in_title:
      self.title_parts.append(data)
    if self._in_h1:
      self.h1_parts.append(data)
    if self._in_heading:
      self._cur_heading.append(data)
    if self._in_li:
      self._cur_li.append(data)
    cleaned = clean_space(data)
    if cleaned:
      self.text_chunks.append(cleaned)


def infer_category(text: str) -> str:
  hay = text.lower()
  if any(k in hay for k in ("data science", "data analytics", "big data", "dbda", "power bi", "tableau")):
    return "DATA_SCIENCE"
  if any(k in hay for k in ("artificial intelligence", "generative ai", "machine learning", "deep learning", "dai")):
    return "ARTIFICIAL_INTELLIGENCE"
  if any(k in hay for k in ("aws", "azure", "gcp", "cloud", "devops", "kubernetes")):
    return "CLOUD_COMPUTING"
  if any(k in hay for k in ("cyber", "ethical hacking", "information security", "network security", "soc")):
    return "CYBERSECURITY"
  if any(k in hay for k in ("digital marketing", "seo", "social media", "google ads")):
    return "DIGITAL_MARKETING"
  if any(k in hay for k in ("sap", "finance", "accounting", "business", "management", "tally")):
    return "BUSINESS_FINANCE"
  if any(k in hay for k in ("ui/ux", "ui ux", "figma", "graphic design", "ux design")):
    return "DESIGN"
  return "PROGRAMMING"


def infer_city(url: str, address: Optional[str], default_city: str) -> str:
  hay = f"{url} {address or ''}".lower()
  city_aliases = [
    ("Bengaluru", ("bangalore", "bengaluru")),
    ("Hyderabad", ("hyderabad", "ameerpet", "madhapur")),
    ("Pune", ("pune", "hinjewadi", "baner", "kothrud")),
    ("Chennai", ("chennai", "velachery", "tambaram", "anna nagar")),
    ("Mumbai", ("mumbai", "andheri", "thane", "borivali")),
    ("Delhi NCR", ("delhi", "noida", "gurugram", "gurgaon")),
  ]
  for canonical, tokens in city_aliases:
    if any(t in hay for t in tokens):
      return canonical
  if "online" in url.lower():
    return "Online (Pan-India)"
  return default_city


def extract_json_ld_blocks(html_text: str) -> List[Dict[str, Any]]:
  blocks: List[Dict[str, Any]] = []
  pattern = re.compile(
    r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
  )
  for raw in pattern.findall(html_text):
    try:
      parsed = json.loads(raw.strip())
    except Exception:
      continue
    _flatten_json_ld(parsed, blocks)
  return blocks


def _flatten_json_ld(obj: Any, out: List[Dict[str, Any]]) -> None:
  if isinstance(obj, list):
    for item in obj:
      _flatten_json_ld(item, out)
  elif isinstance(obj, dict):
    if isinstance(obj.get("@graph"), list):
      for item in obj["@graph"]:
        _flatten_json_ld(item, out)
    else:
      out.append(obj)


def extract_fee_inr(text: str, json_ld_blocks: List[Dict[str, Any]]) -> Optional[int]:
  for block in json_ld_blocks:
    if block.get("@type") in ("Course", "Product", "EducationEvent"):
      offers = block.get("offers")
      offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
      for offer in offer_list:
        if not isinstance(offer, dict):
          continue
        currency = str(offer.get("priceCurrency", "")).upper()
        raw_price = offer.get("price")
        if raw_price is not None and currency in ("", "INR"):
          digits = re.sub(r"[^\d]", "", str(raw_price))
          if digits:
            val = int(digits)
            if 0 <= val <= 500000:
              return val
  fee_m = re.search(
    r"(?:course\s*fee[s]?|tuition\s*fee[s]?|program\s*fee[s]?|fees?)\s*[:\-–]?\s*(?:rs\.?|inr|₹)\s*([0-9][0-9,]{2,6})",
    text,
    re.IGNORECASE,
  )
  if fee_m:
    val = int(fee_m.group(1).replace(",", ""))
    if 500 <= val <= 500000:
      return val
  return None


def extract_duration(text: str, json_ld_blocks: List[Dict[str, Any]]) -> Tuple[Optional[int], Optional[str]]:
  for block in json_ld_blocks:
    if block.get("@type") == "Course":
      tr = str(block.get("timeRequired", "")).strip()
      m_iso = re.match(r"^P(?:(\d+)M)?(?:(\d+)W)?(?:(\d+)D)?(?:T(\d+)H)?$", tr, re.IGNORECASE)
      if m_iso:
        months, weeks, _days, hours = m_iso.groups()
        if months:
          return int(months) * 4, f"{int(months)} months"
        if weeks:
          return int(weeks), f"{int(weeks)} weeks"
        if hours:
          h_val = int(hours)
          return max(1, round(h_val / 10)), f"{h_val} hours"
  m = re.search(
    r"(?:duration|course\s*duration)\s*[:\-–]?\s*(\d{1,3})\s*(weeks?|months?|hours?|hrs)",
    text,
    re.IGNORECASE,
  )
  if m:
    num = int(m.group(1))
    unit = m.group(2).lower()
    if "month" in unit and 1 <= num <= 36:
      return num * 4, f"{num} months"
    if "week" in unit and 1 <= num <= 104:
      return num, f"{num} weeks"
    if ("hour" in unit or "hr" in unit) and 5 <= num <= 2000:
      return max(1, round(num / 10)), f"{num} hours"
  return None, None


def extract_institute_course(
  html_text: str,
  source_url: str,
  institute_name: str,
  base_url: str,
  default_city: str,
  checked_date: str,
  course_id: str,
) -> Optional[Dict[str, Any]]:
  parser = _PageTextParser()
  parser.feed(html_text)
  full_text = " ".join(parser.text_chunks)
  json_ld = extract_json_ld_blocks(html_text)

  title: Optional[str] = None
  description: Optional[str] = None
  for block in json_ld:
    if block.get("@type") in ("Course", "Product", "EducationEvent"):
      cand = clean_space(str(block.get("name", "")))
      if cand and cand.lower() not in (institute_name.lower(), "error", "not found"):
        title = cand
      if block.get("description") and not description:
        description = clean_space(str(block["description"]))
      if title:
        break

  if not title:
    h1 = clean_space(" ".join(parser.h1_parts))
    if h1 and len(h1) <= 120 and h1.lower() != institute_name.lower():
      title = h1
  if not title:
    t_raw = clean_space(" ".join(parser.title_parts))
    if t_raw:
      cand = t_raw.split("|")[0].split(" - ")[0].strip()
      if cand.lower() != institute_name.lower():
        title = cand

  if not title or len(title) < 6 or len(title) > 110:
    return None

  if not description:
    description = parser.meta_description

  phone = parser.tel_links[0] if parser.tel_links else None
  if not phone:
    pm = re.search(r"(\+91[- ]?\d{10}|\b[6-9]\d{9}\b)", full_text)
    if pm:
      phone = pm.group(1)

  email = parser.mailto_links[0] if parser.mailto_links else None
  if not email:
    em = re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", full_text)
    if em:
      email = em.group(0)

  address: Optional[str] = None
  for block in json_ld:
    if isinstance(block.get("address"), dict):
      addr = block["address"]
      parts = [str(addr.get(k, "")).strip() for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode") if addr.get(k)]
      if parts:
        address = ", ".join(parts)
        break

  city = infer_city(source_url, address, default_city)
  low_url = source_url.lower()
  low_text = full_text.lower()
  has_online = "online" in low_url or "online training" in low_text or "live online" in low_text
  has_offline = "classroom" in low_text or "offline" in low_text or city != "Online (Pan-India)"
  mode = "HYBRID" if (has_online and has_offline) else ("ONLINE" if has_online else "OFFLINE")

  fee_inr = extract_fee_inr(full_text, json_ld)
  duration_weeks, duration_label = extract_duration(full_text, json_ld)

  syllabus: List[str] = []
  seen_mod: Set[str] = set()
  for cand in parser.headings + parser.list_items:
    low = cand.lower()
    if any(low.startswith(p) for p in ("module", "unit", "section", "lesson", "week")) and 6 <= len(cand) <= 95:
      if low not in seen_mod:
        seen_mod.add(low)
        syllabus.append(cand)
    if len(syllabus) >= 6:
      break

  certification = (
    "Certificate / completion credential mentioned on official course page"
    if any(k in low_text for k in ("certificate", "certification", "diploma"))
    else None
  )

  if any(k in low_text for k in ("placement assistance", "placement support")):
    placement_status = "AVAILABLE"
    placement_details = "Placement support / assistance mentioned on official course page"
  elif "interview" in low_text and "resume" in low_text:
    placement_status = "LIMITED"
    placement_details = "Resume and interview preparation mentioned on official course page"
  else:
    placement_status = "NOT_AVAILABLE"
    placement_details = None

  has_core = fee_inr is not None or duration_label is not None or bool(syllabus)
  return {
    "id": course_id,
    "title": title,
    "instituteName": institute_name,
    "platformName": "Institute Website",
    "category": infer_category(f"{title} {source_url} {description or ''}"),
    "location": city,
    "learningMode": mode,
    "feeAmountInr": fee_inr,
    "currency": "INR",
    "durationWeeks": duration_weeks,
    "durationLabel": duration_label,
    "description": description,
    "syllabus": syllabus,
    "certificationDetails": certification,
    "placementAssistance": placement_status,
    "placementDetails": placement_details,
    "contact": {
      "address": address,
      "phone": phone,
      "email": email,
      "officialUrl": base_url,
    },
    "sourceUrl": source_url,
    "lastVerifiedDate": checked_date,
    "verificationStatus": "VERIFIED" if has_core else "PARTIAL_INFO",
    "googlePlaceId": None,
    "googleMapsUrl": f"https://www.google.com/maps/search/?api=1&query={quote_plus(f'{institute_name} {city}')}",
    "verifiedRating": None,
    "isFeatured": False,
  }


def crawl_nptel_catalog(robots: RobotsCompliance, checked_date: str) -> List[Dict[str, Any]]:
  """Official NPTEL/IIT frontend catalog JSON (subject to robots.txt check)."""
  courses_url = "https://nptel.ac.in/assets/course.json"
  inst_url = "https://nptel.ac.in/assets/institute.json"
  raw_courses = polite_get(courses_url, robots)
  if not raw_courses:
    return []

  raw_inst = polite_get(inst_url, robots)
  inst_map: Dict[str, str] = {}
  if raw_inst:
    try:
      inst_parsed = json.loads(raw_inst)
      inst_list = inst_parsed if isinstance(inst_parsed, list) else inst_parsed.get("data", [])
      for item in inst_list:
        if isinstance(item, dict):
          iid = str(item.get("inst_id") or item.get("id") or "").strip()
          iname = str(item.get("institute_name") or item.get("name") or "").strip()
          if iid and iname:
            inst_map[iid] = iname
    except Exception:
      pass

  try:
    parsed = json.loads(raw_courses)
  except Exception:
    return []

  items = parsed if isinstance(parsed, list) else parsed.get("data", [])
  out: List[Dict[str, Any]] = []
  for item in items:
    if not isinstance(item, dict):
      continue
    title = clean_space(str(item.get("title") or item.get("course_name") or item.get("name") or ""))
    cid = str(item.get("course_id") or item.get("nc_code") or item.get("id") or "").strip()
    if not title or not cid:
      continue
    discipline = clean_space(str(item.get("discipline") or item.get("category") or ""))
    hay = f"{title} {discipline}".lower()
    if not any(k.replace("-", " ") in hay or k in hay for k in TARGET_KEYWORDS):
      continue

    inst_id = str(item.get("inst_id") or "").strip()
    institute = clean_space(str(item.get("institute_name") or item.get("institute") or inst_map.get(inst_id) or "IIT / NPTEL"))
    dur_raw = str(item.get("duration") or "").strip()
    dur_m = re.search(r"(\d+)", dur_raw)
    weeks = int(dur_m.group(1)) if dur_m else None
    source_url = str(item.get("url") or "").strip()
    if not source_url.startswith("https://"):
      source_url = f"https://nptel.ac.in/courses/{cid}"

    instructor = clean_space(str(item.get("coordinator") or item.get("professor") or ""))
    desc_parts = [f"NPTEL online certification course from {institute}."]
    if instructor:
      desc_parts.append(f"Coordinator: {instructor}.")
    if discipline:
      desc_parts.append(f"Discipline: {discipline}.")

    out.append(
      {
        "id": f"nptel-{cid}",
        "title": title,
        "instituteName": institute,
        "platformName": "NPTEL / SWAYAM",
        "category": infer_category(f"{title} {discipline}"),
        "location": "Online (Pan-India)",
        "learningMode": "ONLINE",
        "feeAmountInr": 0,
        "currency": "INR",
        "durationWeeks": weeks,
        "durationLabel": f"{weeks} weeks" if weeks else None,
        "description": " ".join(desc_parts),
        "syllabus": [],
        "certificationDetails": "Free online enrollment; optional proctored NPTEL exam certificate.",
        "placementAssistance": "NOT_AVAILABLE",
        "placementDetails": None,
        "contact": {
          "address": None,
          "phone": None,
          "email": None,
          "officialUrl": "https://nptel.ac.in",
        },
        "sourceUrl": source_url,
        "lastVerifiedDate": checked_date,
        "verificationStatus": "VERIFIED" if weeks else "PARTIAL_INFO",
        "googlePlaceId": None,
        "googleMapsUrl": None,
        "verifiedRating": None,
        "isFeatured": False,
      }
    )
    if len(out) >= MAX_NPTEL_COURSES:
      break
  return out


def crawl_edx_rss(robots: RobotsCompliance, checked_date: str) -> List[Dict[str, Any]]:
  """Official edX public course RSS feed (strictly gated by edx.org/robots.txt)."""
  rss_url = "https://www.edx.org/api/v2/report/course-feed/rss"
  xml_text = polite_get(rss_url, robots)
  if not xml_text:
    return []
  out: List[Dict[str, Any]] = []
  try:
    root = ET.fromstring(xml_text)
  except ET.ParseError:
    return []

  for item in root.findall(".//item"):
    title = clean_space(item.findtext("title") or "")
    link = (item.findtext("link") or "").strip()
    desc = clean_space(re.sub(r"<[^>]+>", " ", item.findtext("description") or ""))
    if not title or not link.startswith("https://"):
      continue
    if not any(k.replace("-", " ") in f"{title} {desc}".lower() for k in TARGET_KEYWORDS):
      continue

    digest = hashlib.sha1(link.encode("utf-8")).hexdigest()[:8]
    out.append(
      {
        "id": f"edx-{digest}",
        "title": title,
        "instituteName": "edX",
        "platformName": "edX",
        "category": infer_category(f"{title} {desc}"),
        "location": "Online (Pan-India)",
        "learningMode": "ONLINE",
        "feeAmountInr": None,
        "currency": "INR",
        "durationWeeks": None,
        "durationLabel": None,
        "description": desc[:320] if desc else None,
        "syllabus": [],
        "certificationDetails": "Verified certificate option available on edX",
        "placementAssistance": "NOT_AVAILABLE",
        "placementDetails": None,
        "contact": {
          "address": None,
          "phone": None,
          "email": None,
          "officialUrl": "https://www.edx.org",
        },
        "sourceUrl": link,
        "lastVerifiedDate": checked_date,
        "verificationStatus": "PARTIAL_INFO",
        "googlePlaceId": None,
        "googleMapsUrl": None,
        "verifiedRating": None,
        "isFeatured": False,
      }
    )
    if len(out) >= MAX_EDX_COURSES:
      break
  return out


def check_coursera_permissions(robots: RobotsCompliance) -> None:
  """Verifies Coursera robots.txt before attempting any request (never bypasses Disallow)."""
  for probe in (
    "https://api.coursera.org/api/courses.v1",
    "https://www.coursera.org/sitemap.xml",
  ):
    if robots.is_allowed(probe):
      print(f"INFO (Coursera endpoint allowed by robots.txt): {probe}")
    else:
      print(f"SKIP (Coursera disallowed by robots.txt / requires Partner OAuth): {probe}")


def parse_sitemap_urls(sitemap_url: str, robots: RobotsCompliance, max_sub: int = 2) -> List[str]:
  xml_text = polite_get(sitemap_url, robots)
  if not xml_text:
    return []
  try:
    root = ET.fromstring(xml_text)
  except ET.ParseError:
    return []

  discovered: List[str] = []
  if "sitemapindex" in root.tag.lower():
    sub_urls = [e.text.strip() for e in root.iter() if e.tag.lower().endswith("loc") and e.text]
    prioritized = [u for u in sub_urls if "course" in u.lower() or "page" in u.lower()]
    for sub in (prioritized or sub_urls)[:max_sub]:
      discovered.extend(parse_sitemap_urls(sub, robots, max_sub=1))
  else:
    for elem in root.iter():
      if elem.tag.lower().endswith("loc") and elem.text:
        loc = elem.text.strip()
        low = loc.lower()
        if any(k in low for k in TARGET_KEYWORDS) and not any(b in low for b in EXCLUDED_URL_FRAGMENTS):
          discovered.append(loc)
  return discovered


def crawl_indian_institutes(
  seeds_path: Path,
  robots: RobotsCompliance,
  checked_date: str,
) -> List[Dict[str, Any]]:
  seeds_data = json.loads(seeds_path.read_text(encoding="utf-8"))
  courses: List[Dict[str, Any]] = []
  seen_urls: Set[str] = set()

  for inst in seeds_data.get("institutes", []):
    inst_id = inst["id"]
    inst_name = inst["instituteName"]
    base_url = inst["baseUrl"]
    default_city = inst["defaultCity"]

    candidates: List[str] = list(inst.get("seedUrls", []))
    if len(candidates) < MAX_COURSES_PER_INSTITUTE:
      for sm in inst.get("sitemapUrls", []):
        for sm_url in parse_sitemap_urls(sm, robots, max_sub=2):
          if sm_url not in candidates:
            candidates.append(sm_url)

    extracted_count = 0
    for url in candidates:
      if extracted_count >= MAX_COURSES_PER_INSTITUTE:
        break
      if url in seen_urls:
        continue
      html_text = polite_get(url, robots)
      if not html_text:
        continue
      digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
      course = extract_institute_course(
        html_text=html_text,
        source_url=url,
        institute_name=inst_name,
        base_url=base_url,
        default_city=default_city,
        checked_date=checked_date,
        course_id=f"{inst_id}-{digest}",
      )
      if course is not None:
        seen_urls.add(url)
        courses.append(course)
        extracted_count += 1
        print(f"EXTRACTED: {course['title']} | {course['location']} | {url}")
  return courses


def dedupe_courses(courses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
  seen_keys: Set[Tuple[str, str]] = set()
  seen_urls: Set[str] = set()
  unique: List[Dict[str, Any]] = []
  for course in courses:
    url = str(course.get("sourceUrl") or "").strip()
    if not url.startswith("https://"):
      continue
    norm_title = re.sub(r"[^a-z0-9]+", " ", str(course.get("title", "")).lower()).strip()
    norm_inst = re.sub(r"[^a-z0-9]+", " ", str(course.get("instituteName", "")).lower()).strip()
    key = (norm_title, norm_inst)
    if key in seen_keys or url.lower() in seen_urls:
      continue
    seen_keys.add(key)
    seen_urls.add(url.lower())
    unique.append(course)
  return unique


def run_crawl(seeds_path: Path, docs_output_path: Path) -> Dict[str, Any]:
  robots = RobotsCompliance(user_agent=USER_AGENT, min_delay=DEFAULT_REQUEST_DELAY_SECONDS)
  checked_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

  check_coursera_permissions(robots)

  raw_courses: List[Dict[str, Any]] = []
  raw_courses.extend(crawl_indian_institutes(seeds_path, robots, checked_date))
  raw_courses.extend(crawl_nptel_catalog(robots, checked_date))
  raw_courses.extend(crawl_edx_rss(robots, checked_date))

  courses = dedupe_courses(raw_courses)

  if not courses and docs_output_path.exists():
    print("WARN: Zero courses fetched in this run; preserving existing docs/courses.json.")
    return json.loads(docs_output_path.read_text(encoding="utf-8"))

  # Ensure up to 8 featured highlights across distinct categories
  featured_cats: Set[str] = set()
  for course in courses:
    cat = str(course["category"])
    if cat not in featured_cats:
      course["isFeatured"] = True
      featured_cats.add(cat)
    if len(featured_cats) >= 8:
      break

  locations = ["All Locations"] + sorted({str(c["location"]) for c in courses if c.get("location")})
  payload = {
    "schemaVersion": 1,
    "generatedAt": datetime.now(timezone.utc).isoformat(),
    "sourcePolicy": "Permitted public catalogs, RSS/sitemaps, and robots.txt-compliant Indian institute pages; missing fields are null.",
    "locations": locations,
    "courses": courses,
  }

  docs_output_path.parent.mkdir(parents=True, exist_ok=True)
  docs_output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
  print(f"Published {len(courses)} unique courses to {docs_output_path}")
  return payload


if __name__ == "__main__":
  repo_root = Path(__file__).resolve().parents[1]
  run_crawl(
    seeds_path=Path(__file__).parent / "seeds.json",
    docs_output_path=repo_root / "docs" / "courses.json",
  )
