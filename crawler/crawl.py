"""Polite, zero-cost CourseFinder catalog crawler for GitHub Actions & GitHub Pages.

Collects course listings ONLY from official public catalogs, permitted RSS/sitemaps,
robots.txt-verified public institute websites, and local official affiliate feeds (`feeds/`).
Never invents missing fees, durations, contacts, learning modes, locations, or ratings.

Outputs:
  - `docs/courses.json`      Merged & deduplicated course catalog matching CourseFinder schema.
  - `docs/crawl_report.json` Quality, coverage, per-source, per-city, null-field, and error report.

Usage:
    python3 crawler/crawl.py
"""

from __future__ import annotations

import gzip
import hashlib
import html as html_lib
import json
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urljoin, urlparse

try:
  from crawler.import_feeds import load_affiliate_feeds
except ImportError:
  from import_feeds import load_affiliate_feeds

USER_AGENT = "CourseFinderCatalogBot/1.0 (+https://github.com/coursefinder/catalog; polite public course indexer)"
DEFAULT_REQUEST_DELAY_SECONDS = 1.0
MAX_RUN_SECONDS = 60 * 60  # Hard 60-minute cap for the entire crawl run
SAVE_BUFFER_SECONDS = 60   # Reserve final 60s to flush JSON & report cleanly
MAX_SITEMAP_DEPTH = 4
MAX_DESCRIPTION_CHARS = 300

NON_COURSE_URL_FRAGMENTS = (
  "/tutorials/",
  "/tutorial/",
  "/blog/",
  "/blogs/",
  "/article/",
  "/articles/",
  "/news/",
  "/events/",
  "/interview-questions",
  "/interview_questions",
  "landing-page",
  "/wp-content/",
  "/wp-json/",
  "/wp-includes/",
  "/tag/",
  "/category/",
  "/author/",
  "/privacy-policy",
  "/terms-and-conditions",
  "/terms-of-use",
  "/refund-policy",
  "/about-us",
  "/contact-us",
  "/testimonials",
  "/reviews",
  "/gallery",
  "/careers",
  "/hire-from-us",
  "/placed-students",
)

SKIP_EXTENSIONS = (
  ".pdf",
  ".jpg",
  ".jpeg",
  ".png",
  ".gif",
  ".webp",
  ".svg",
  ".css",
  ".js",
  ".zip",
  ".xlsx",
  ".xls",
  ".doc",
  ".docx",
)

COURSE_URL_HINTS = (
  "course",
  "training",
  "classes",
  "bootcamp",
  "certification",
  "certificate",
  "diploma",
  "program",
  "learn/",
  "python",
  "java",
  "aws",
  "azure",
  "cloud",
  "devops",
  "data-science",
  "data-analytics",
  "machine-learning",
  "artificial-intelligence",
  "generative-ai",
  "cyber",
  "digital-marketing",
  "sap",
  "salesforce",
  "ui-ux",
  "full-stack",
  "fullstack",
  "selenium",
  "testing",
  "power-bi",
  "tableau",
  "sql",
  "dac",
  "dbda",
  "dai",
  "ditiss",
)

TECH_WORDS_NOT_CITIES = {
  "python",
  "java",
  "aws",
  "azure",
  "cloud",
  "devops",
  "data",
  "science",
  "analytics",
  "machine",
  "learning",
  "artificial",
  "intelligence",
  "cyber",
  "security",
  "digital",
  "marketing",
  "sap",
  "ui",
  "ux",
  "design",
  "software",
  "testing",
  "full",
  "stack",
  "advanced",
  "computing",
  "india",
  "english",
  "hindi",
  "2025",
  "2026",
  "2027",
  "demand",
  "months",
  "weeks",
  "days",
  "hours",
}

CANONICAL_CITIES: List[Tuple[str, Tuple[str, ...]]] = [
  ("Bengaluru", ("bengaluru", "bangalore", "btm layout", "marathahalli", "koramangala", "indiranagar", "rajajinagar", "jayanagar", "electronic city", "hebbal")),
  ("Hyderabad", ("hyderabad", "ameerpet", "madhapur", "hitec city", "kphb", "kukatpally", "dilsukhnagar", "gachibowli", "secunderabad")),
  ("Pune", ("pune", "hinjewadi", "baner", "kothrud", "viman nagar", "wakad", "shivajinagar", "kharadi", "pimpri", "chinchwad", "fc road", "deccan")),
  ("Chennai", ("chennai", "velachery", "tambaram", "anna nagar", "tidel", "t nagar", "adyar", "omr", "porur", "guindy", "chromepet")),
  ("Mumbai", ("mumbai", "navi mumbai", "andheri", "thane", "borivali", "dadar", "bandra", "lower parel", "powai", "vashi", "kalyan")),
  ("Coimbatore", ("coimbatore", "gandhipuram", "peelamedu", "rs puram")),
  ("Madurai", ("madurai",)),
  ("Trichy", ("trichy", "tiruchirappalli")),
  ("Salem", ("salem",)),
  ("Pondicherry", ("pondicherry", "puducherry")),
  ("Noida", ("noida", "greater noida")),
  ("Gurugram", ("gurugram", "gurgaon", "cyber hub")),
  ("Delhi NCR", ("new delhi", "delhi ncr", "delhi", "laxmi nagar", "pitampura", "south ex", "connaught place", "dwarka")),
  ("Ghaziabad", ("ghaziabad",)),
  ("Faridabad", ("faridabad",)),
  ("Jaipur", ("jaipur",)),
  ("Kolkata", ("kolkata", "salt lake", "sector v")),
  ("Ahmedabad", ("ahmedabad", "sg highway")),
  ("Surat", ("surat",)),
  ("Vadodara", ("vadodara", "baroda")),
  ("Kochi", ("kochi", "cochin", "ernakulam", "kakkanad")),
  ("Thiruvananthapuram", ("thiruvananthapuram", "trivandrum")),
  ("Chandigarh", ("chandigarh",)),
  ("Mohali", ("mohali",)),
  ("Jalandhar", ("jalandhar",)),
  ("Indore", ("indore", "vijay nagar")),
  ("Bhopal", ("bhopal",)),
  ("Nagpur", ("nagpur",)),
  ("Lucknow", ("lucknow", "gomti nagar")),
  ("Bhubaneswar", ("bhubaneswar",)),
  ("Visakhapatnam", ("visakhapatnam", "vizag")),
  ("Vijayawada", ("vijayawada",)),
  ("Mysuru", ("mysuru", "mysore")),
  ("Mangaluru", ("mangaluru", "mangalore")),
  ("Patna", ("patna",)),
]

SYLLABUS_NOISE_EXACT = {
  "module",
  "modules",
  "module by module",
  "module by module.",
  "weekend training",
  "weekday training",
  "weekend batch",
  "weekday batch",
  "topics targeting",
  "course syllabus",
  "syllabus",
  "curriculum",
  "download syllabus",
  "download curriculum",
  "course content",
  "upcoming batches",
  "batch schedule",
  "weekends",
  "weekdays",
  "overview",
}


def clean_space(value: str) -> str:
  return re.sub(r"\s+", " ", html_lib.unescape(value or "")).strip()


def truncate_description(text: Optional[str], max_chars: int = MAX_DESCRIPTION_CHARS) -> Optional[str]:
  cleaned = clean_space(text or "")
  if not cleaned:
    return None
  if len(cleaned) <= max_chars:
    return cleaned
  clipped = cleaned[: max_chars - 3].rsplit(" ", 1)[0].strip()
  return (clipped or cleaned[: max_chars - 3]).rstrip(" ,.;:") + "..."


def normalize_url_key(url: str) -> str:
  parsed = urlparse(url.strip())
  host = parsed.netloc.lower()
  if host.startswith("www."):
    host = host[4:]
  path = parsed.path.rstrip("/") or "/"
  query = f"?{parsed.query}" if parsed.query else ""
  return f"{parsed.scheme.lower()}://{host}{path}{query}"


@dataclass
class FetchResult:
  url: str
  http_status: Optional[int]
  text: Optional[str]
  error: Optional[str] = None
  allowed: bool = True


class RobotsCompliance:
  """RFC 9309-compliant robots.txt cache + polite per-origin Crawl-delay + Sitemap discovery."""

  def __init__(self, user_agent: str = USER_AGENT, min_delay: float = DEFAULT_REQUEST_DELAY_SECONDS) -> None:
    self.user_agent = user_agent
    self.min_delay = min_delay
    self._parsers: Dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}
    self._allow_all: Dict[str, bool] = {}
    self._robots_errors: Dict[str, Optional[str]] = {}
    self._sitemaps: Dict[str, List[str]] = {}
    self._last_request_at: Dict[str, float] = {}

  def _decode_response(self, resp: Any, raw: bytes) -> str:
    encoding = ""
    try:
      encoding = (resp.headers.get("Content-Encoding") or "").lower()
    except Exception:
      pass
    if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
      try:
        raw = gzip.decompress(raw)
      except Exception:
        pass
    return raw.decode("utf-8", errors="ignore")

  def _ensure_loaded(self, url: str) -> None:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin in self._parsers or origin in self._allow_all:
      return

    robots_url = f"{origin}/robots.txt"
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(robots_url)
    self._sitemaps[origin] = []
    self._robots_errors[origin] = None

    req = urllib.request.Request(
      robots_url,
      headers={
        "User-Agent": self.user_agent,
        "Accept": "text/plain,*/*;q=0.8",
        "Accept-Encoding": "gzip",
      },
    )
    try:
      with urllib.request.urlopen(req, timeout=12) as resp:
        status = getattr(resp, "status", 200)
        body = self._decode_response(resp, resp.read())
        lines = body.splitlines()
        rp.parse(lines)
        self._parsers[origin] = rp
        self._allow_all[origin] = False
        self._sitemaps[origin] = re.findall(r"(?im)^Sitemap:\s*(https?://\S+)", body)
        print(f"[ROBOTS] {robots_url} -> HTTP {status} | sitemaps={len(self._sitemaps[origin])}")
    except urllib.error.HTTPError as exc:
      if exc.code in (404, 410):
        # Per RFC 9309, missing robots.txt (404/410) means no crawling restrictions.
        self._parsers[origin] = None
        self._allow_all[origin] = True
        print(f"[ROBOTS] {robots_url} -> HTTP {exc.code} (no robots.txt restrictions)")
      else:
        self._parsers[origin] = None
        self._allow_all[origin] = False
        self._robots_errors[origin] = f"HTTP {exc.code} {exc.reason}"
        print(f"[ROBOTS] {robots_url} -> HTTP {exc.code} ({exc.reason}); disallowing origin safely")
    except Exception as exc:
      self._parsers[origin] = None
      self._allow_all[origin] = False
      self._robots_errors[origin] = f"{type(exc).__name__}: {exc}"
      print(f"[ROBOTS] {robots_url} -> ERROR {self._robots_errors[origin]}; disallowing origin safely")

  def get_sitemaps(self, url: str) -> List[str]:
    self._ensure_loaded(url)
    parsed = urlparse(url)
    return list(self._sitemaps.get(f"{parsed.scheme}://{parsed.netloc}", []))

  def get_robots_error(self, url: str) -> Optional[str]:
    parsed = urlparse(url)
    return self._robots_errors.get(f"{parsed.scheme}://{parsed.netloc}")

  def is_allowed(self, url: str) -> bool:
    self._ensure_loaded(url)
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if self._allow_all.get(origin):
      return True
    rp = self._parsers.get(origin)
    if rp is None:
      return False
    try:
      return rp.can_fetch(self.user_agent, url)
    except Exception:
      return False

  def wait_politely(self, url: str) -> None:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    rp = self._parsers.get(origin)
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


def polite_get(url: str, robots: RobotsCompliance, timeout: int = 15) -> FetchResult:
  if not url.startswith(("https://", "http://")):
    return FetchResult(url=url, http_status=None, text=None, error="Unsupported URL scheme", allowed=False)
  if not robots.is_allowed(url):
    err = robots.get_robots_error(url) or "Disallowed by robots.txt"
    return FetchResult(url=url, http_status=None, text=None, error=err, allowed=False)

  robots.wait_politely(url)
  req = urllib.request.Request(
    url,
    headers={
      "User-Agent": USER_AGENT,
      "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8",
      "Accept-Encoding": "gzip",
    },
  )
  try:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      status = getattr(resp, "status", 200)
      raw = resp.read()
      encoding = (resp.headers.get("Content-Encoding") or "").lower()
      if "gzip" in encoding or url.lower().endswith(".gz") or raw[:2] == b"\x1f\x8b":
        try:
          raw = gzip.decompress(raw)
        except Exception:
          pass
      text = raw.decode("utf-8", errors="ignore")
      return FetchResult(url=resp.geturl() or url, http_status=status, text=text, error=None, allowed=True)
  except urllib.error.HTTPError as exc:
    return FetchResult(url=url, http_status=exc.code, text=None, error=f"HTTP {exc.code} {exc.reason}", allowed=True)
  except Exception as exc:
    return FetchResult(url=url, http_status=None, text=None, error=f"{type(exc).__name__}: {exc}", allowed=True)


class _PageTextParser(HTMLParser):
  """Extracts head meta/title, links, and strictly main-body text (ignoring nav/header/footer/aside)."""

  SCRIPT_TAGS = {"script", "style", "noscript", "svg"}
  CHROME_TAGS = {"nav", "header", "footer", "aside"}

  def __init__(self) -> None:
    super().__init__(convert_charrefs=True)
    self._script_depth = 0
    self._chrome_depth = 0
    self._in_title = False
    self._in_h1 = False
    self._in_heading = False
    self._in_li = False

    self.title_parts: List[str] = []
    self.h1_parts: List[str] = []
    self.main_headings: List[str] = []
    self.main_list_items: List[str] = []
    self.meta_description: Optional[str] = None
    self.og_image: Optional[str] = None
    self.tel_links: List[str] = []
    self.mailto_links: List[str] = []
    self.links: List[Tuple[str, str]] = []
    self.main_text_chunks: List[str] = []
    self.all_text_chunks: List[str] = []

    self._cur_heading: List[str] = []
    self._cur_li: List[str] = []
    self._in_a = False
    self._cur_a_href = ""
    self._cur_a_text: List[str] = []

  def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
    tag_l = tag.lower()
    attr_map = {k.lower(): (v or "") for k, v in attrs}

    if tag_l in self.SCRIPT_TAGS:
      self._script_depth += 1
      return

    if tag_l == "meta":
      name = attr_map.get("name", "").lower()
      prop = attr_map.get("property", "").lower()
      if name == "description" and not self.meta_description:
        content = clean_space(attr_map.get("content", ""))
        if content:
          self.meta_description = content
      elif prop == "og:description" and not self.meta_description:
        content = clean_space(attr_map.get("content", ""))
        if content:
          self.meta_description = content
      elif prop == "og:image" and not self.og_image:
        img = attr_map.get("content", "").strip()
        if img.startswith("https://"):
          self.og_image = img
      return

    if tag_l in self.CHROME_TAGS:
      self._chrome_depth += 1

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
      elif href and not href.startswith("#"):
        self._in_a = True
        self._cur_a_href = href
        self._cur_a_text = []

    if self._script_depth > 0:
      return
    if tag_l == "title":
      self._in_title = True
    elif tag_l == "h1":
      self._in_h1 = True
    elif self._chrome_depth == 0:
      if tag_l in ("h2", "h3", "h4"):
        self._in_heading = True
        self._cur_heading = []
      elif tag_l == "li":
        self._in_li = True
        self._cur_li = []

  def handle_endtag(self, tag: str) -> None:
    tag_l = tag.lower()
    if tag_l in self.SCRIPT_TAGS:
      if self._script_depth > 0:
        self._script_depth -= 1
      return

    if tag_l == "a" and self._in_a:
      self._in_a = False
      txt = clean_space("".join(self._cur_a_text))
      if self._cur_a_href:
        self.links.append((self._cur_a_href, txt))
      self._cur_a_href = ""
      self._cur_a_text = []

    if tag_l in self.CHROME_TAGS:
      if self._chrome_depth > 0:
        self._chrome_depth -= 1

    if tag_l == "title":
      self._in_title = False
    elif tag_l == "h1":
      self._in_h1 = False
    elif tag_l in ("h2", "h3", "h4") and self._in_heading:
      self._in_heading = False
      txt = clean_space("".join(self._cur_heading))
      if txt:
        self.main_headings.append(txt)
      self._cur_heading = []
    elif tag_l == "li" and self._in_li:
      self._in_li = False
      txt = clean_space("".join(self._cur_li))
      if txt:
        self.main_list_items.append(txt)
      self._cur_li = []

  def handle_data(self, data: str) -> None:
    if self._script_depth > 0:
      return
    if self._in_a:
      self._cur_a_text.append(data)
    if self._in_title:
      self.title_parts.append(data)
    if self._in_h1:
      self.h1_parts.append(data)
    if self._in_heading and self._chrome_depth == 0:
      self._cur_heading.append(data)
    if self._in_li and self._chrome_depth == 0:
      self._cur_li.append(data)
    cleaned = clean_space(data)
    if cleaned:
      self.all_text_chunks.append(cleaned)
      if self._chrome_depth == 0:
        self.main_text_chunks.append(cleaned)


def infer_category(title: str, source_url: str = "") -> str:
  """Classifies strictly from course title first (never meta description), falling back to URL slug."""
  def _match(text: str) -> Optional[str]:
    low = f" {text.lower()} "
    if any(k in low for k in ("digital marketing", "seo", "sem ", "smm ", "ppc ", "google ads", "meta ads", "social media marketing", "content marketing", "performance marketing")):
      return "DIGITAL_MARKETING"
    if any(k in low for k in ("cyberark", "cyber security", "cybersecurity", "ethical hacking", "penetration", "soc analyst", "network security", "information security", "infosec", "vapt", "ceh ", "cissp", "cisa", "splunk", "itiss", "security")):
      return "CYBERSECURITY"
    if any(k in low for k in ("aws", "amazon web services", "azure", "gcp", "google cloud", "cloud computing", "cloud architect", "cloud ", "devops", "devsecops", "kubernetes", "docker", "terraform", "ansible", "jenkins", "sysops", "redhat", "openstack", "sre")):
      return "CLOUD_COMPUTING"
    if any(k in low for k in ("data science", "data analytics", "data analyst", "big data", "dbda", "data engineering", "power bi", "tableau", " sas ", "with sas", "sql", "etl", "informatica", "snowflake", "databricks", "business intelligence", "data warehousing", "hadoop", "spark", "data visualization")):
      return "DATA_SCIENCE"
    if any(k in low for k in ("artificial intelligence", "generative ai", "gen ai", "agentic ai", "machine learning", "deep learning", "nlp", "natural language processing", "computer vision", "llm", "langchain", "pytorch", "tensorflow", "prompt engineering", "generative")):
      return "ARTIFICIAL_INTELLIGENCE"
    if re.search(r"\b(ai|dai)\b", low):
      return "ARTIFICIAL_INTELLIGENCE"
    if any(k in low for k in ("ui/ux", "ui ux", "ui-ux", "ux design", "ui design", "figma", "graphic design", "web design", "adobe xd", "photoshop", "illustrator", "motion graphics", "autocad", "animation")):
      return "DESIGN"
    if any(k in low for k in ("sap ", " sap", "salesforce", "tally", "gst ", "financial modeling", "finance", "accounting", "business analyst", "scrum", "pmp", "agile", "product management", "excel", "erp")):
      return "BUSINESS_FINANCE"
    if any(k in low for k in ("python", "java", "ajax", "javascript", "typescript", "react", "angular", "node", "full stack", "fullstack", "c++", "c#", ".net", "dotnet", "spring", "django", "flask", "php", "golang", "rust", "kotlin", "swift", "android", "ios", "flutter", "selenium", "software testing", "automation testing", "qa ", "dsa", "data structures", "web development", "html", "css", "mern", "mean", "pgcp-ac", "dac", "advanced computing", "mobile computing", "embedded systems")):
      return "PROGRAMMING"
    return None

  cat = _match(title)
  if cat:
    return cat
  slug = urlparse(source_url).path.replace("-", " ").replace("/", " ")
  return _match(slug) or "PROGRAMMING"


def _match_canonical_city(text: str) -> Optional[str]:
  low = text.lower()
  for canonical, tokens in CANONICAL_CITIES:
    for token in tokens:
      if re.search(rf"\b{re.escape(token)}\b", low):
        return canonical
  return None


def infer_city_from_title_or_url(
  title: str,
  source_url: str,
  learning_mode: Optional[str],
) -> Optional[str]:
  """Extracts city strictly from course title or URL slug (never defaults to institute HQ)."""
  # 1. Explicit "in <City>" at the end/inside title or URL slug
  city_in_title = _match_canonical_city(title)
  if city_in_title:
    return city_in_title

  slug = urlparse(source_url).path.replace("-", " ").replace("_", " ")
  city_in_url = _match_canonical_city(slug)
  if city_in_url:
    return city_in_url

  # 2. Catch any new Indian city explicitly named via "in <City>" in title or "-in-<city>" in URL
  m_title = re.search(r"\bin\s+([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})?)\s*$", title.strip())
  if m_title:
    candidate = m_title.group(1).strip()
    if candidate.lower() not in TECH_WORDS_NOT_CITIES:
      return candidate

  m_url = re.search(r"(?:^|/|-)(?:in|at)[-_]+([a-z]{3,})(?:/|$)", urlparse(source_url).path.lower())
  if m_url:
    candidate = m_url.group(1).strip()
    if candidate not in TECH_WORDS_NOT_CITIES and candidate not in ("online", "offline", "hybrid"):
      return candidate.title()

  if learning_mode == "ONLINE" or re.search(r"\bonline\b", title, re.IGNORECASE):
    return "Online"

  return None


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


def infer_learning_mode(main_text: str, title: str, source_url: str, json_ld_blocks: List[Dict[str, Any]]) -> Optional[str]:
  """Returns ONLINE / OFFLINE / HYBRID only if explicitly stated on the page; otherwise None."""
  for block in json_ld_blocks:
    if block.get("@type") != "Course":
      continue
    instances = block.get("hasCourseInstance")
    inst_list = instances if isinstance(instances, list) else ([instances] if isinstance(instances, dict) else [])
    modes = " ".join(str(i.get("courseMode", "")) for i in inst_list if isinstance(i, dict)).lower()
    if modes:
      has_on = any(w in modes for w in ("online", "blended", "virtual"))
      has_off = any(w in modes for w in ("onsite", "offline", "in-person", "classroom", "blended"))
      if "hybrid" in modes or "blended" in modes or (has_on and has_off):
        return "HYBRID"
      if has_on:
        return "ONLINE"
      if has_off:
        return "OFFLINE"

  low_url = source_url.lower()
  low_main = f"{title} {main_text}".lower()

  has_hybrid = bool(
    re.search(r"\b(hybrid\s+(?:mode|training|classes|learning|program)|online\s*(?:\+|&|and|/)\s*(?:offline|classroom))\b", low_main)
  )
  has_online = bool(
    re.search(r"\b(online\s+(?:training|course|classes|mode|certification)|live\s+online|self[- ]paced\s+online|instructor[- ]led\s+online)\b", low_main)
    or "online" in low_url
  )
  has_offline = bool(
    re.search(r"\b(classroom\s+(?:training|course|classes|sessions)|offline\s+(?:training|classes|mode|course)|in[- ]person\s+(?:training|classes))\b", low_main)
  )

  if has_hybrid or (has_online and has_offline):
    return "HYBRID"
  if has_online:
    return "ONLINE"
  if has_offline:
    return "OFFLINE"
  return None


def extract_fee_inr(main_text: str, json_ld_blocks: List[Dict[str, Any]]) -> Optional[int]:
  """Extracts INR fee ONLY if one unambiguous fee belongs to the course; otherwise None."""
  json_ld_prices: Set[int] = set()
  for block in json_ld_blocks:
    if block.get("@type") in ("Course", "Product", "EducationEvent"):
      if block.get("isAccessibleForFree") is True:
        json_ld_prices.add(0)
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
            if val == 0 or 500 <= val <= 500000:
              json_ld_prices.add(val)

  if len(json_ld_prices) == 1:
    return next(iter(json_ld_prices))
  if len(json_ld_prices) > 1:
    return None

  text_candidates: Set[int] = set()
  fee_regex = re.compile(
    r"(?:course\s*fee[s]?|program\s*fee[s]?|tuition\s*fee[s]?|training\s*fee[s]?|total\s*fee[s]?|fee\s*structure)\s*[:\-–]?\s*(?:rs\.?|inr|₹)\s*([0-9][0-9,]{2,6})",
    re.IGNORECASE,
  )
  disqualifiers = ("emi", "save", "discount", "off ", "worth", "bonus", "salary", "package", "lpa", "stipend", "starting from", "per month")
  for m in fee_regex.finditer(main_text):
    ctx = main_text[max(0, m.start() - 40) : min(len(main_text), m.end() + 40)].lower()
    if any(d in ctx for d in disqualifiers):
      continue
    val = int(m.group(1).replace(",", ""))
    if 500 <= val <= 500000:
      text_candidates.add(val)

  if len(text_candidates) == 1:
    return next(iter(text_candidates))
  return None


def extract_duration(main_text: str, json_ld_blocks: List[Dict[str, Any]]) -> Tuple[Optional[int], Optional[str]]:
  """Extracts duration (including ranges like '50-60 hours' and '03 Months') from page text or JSON-LD."""
  for block in json_ld_blocks:
    if block.get("@type") == "Course":
      tr = str(block.get("timeRequired", "")).strip()
      m_iso = re.match(r"^P(?:(\d+)M)?(?:(\d+)W)?(?:(\d+)D)?(?:T(\d+)H)?$", tr, re.IGNORECASE)
      if m_iso:
        months, weeks, days, hours = m_iso.groups()
        if months:
          m_val = int(months)
          return m_val * 4, f"{m_val} months"
        if weeks:
          w_val = int(weeks)
          return w_val, f"{w_val} weeks"
        if days:
          d_val = int(days)
          return max(1, round(d_val / 7.0)), f"{d_val} days"
        if hours:
          h_val = int(hours)
          return max(1, round(h_val / 10.0)), f"{h_val} hours"

  patterns = (
    re.compile(r"(?:course\s*duration|training\s*duration|program\s*duration|duration)\s*[:\-–]?\s*(\d{1,3}(?:\s*[-–to]+\s*\d{1,3})?)\s*(months?|weeks?|hours?|hrs?|days?)\b", re.IGNORECASE),
    re.compile(r"\b(\d{1,3}\s*[-–]\s*\d{1,3})\s*(hours?|hrs?|months?|weeks?)\b", re.IGNORECASE),
    re.compile(r"\b(\d{1,2})\s*[- ]?(months?|weeks?)\s+(?:technical\s+training|classroom|online|training|program|course|internship)\b", re.IGNORECASE),
  )
  for pat in patterns:
    m = pat.search(main_text)
    if not m:
      continue
    num_raw = clean_space(m.group(1)).replace(" ", "")
    unit = m.group(2).lower()
    nums = [int(x) for x in re.findall(r"\d+", num_raw)]
    if not nums:
      continue
    avg = sum(nums) / len(nums)
    if "month" in unit and 1 <= avg <= 36:
      label = f"{int(nums[0])} months" if len(nums) == 1 else f"{nums[0]}-{nums[1]} months"
      return round(avg * 4), label
    if "week" in unit and 1 <= avg <= 104:
      label = f"{int(nums[0])} weeks" if len(nums) == 1 else f"{nums[0]}-{nums[1]} weeks"
      return round(avg), label
    if "day" in unit and 5 <= avg <= 365:
      label = f"{int(nums[0])} days" if len(nums) == 1 else f"{nums[0]}-{nums[1]} days"
      return max(1, round(avg / 7.0)), label
    if ("hour" in unit or "hr" in unit) and 4 <= avg <= 2000:
      label = f"{int(nums[0])} hours" if len(nums) == 1 else f"{nums[0]}-{nums[1]} hours"
      return max(1, round(avg / 10.0)), label
  return None, None


def extract_syllabus(parser: _PageTextParser, json_ld_blocks: List[Dict[str, Any]]) -> List[str]:
  """Extracts real module/topic headings and rejects marketing/schedule UI labels."""
  def _is_valid_module(cand: str) -> bool:
    low = cand.lower().strip(" .:-")
    if len(cand) < 8 or len(cand) > 100:
      return False
    if low in SYLLABUS_NOISE_EXACT:
      return False
    if any(bad in low for bad in ("weekend", "weekday", "module by module", "download", "upcoming batch", "enroll", "advisor", "fee", "discount", "offer", "testimonial", "faq", "reviews")):
      return False
    if not re.match(r"^(?:module|unit|section|lesson|chapter|week|topic)\b", low):
      return False
    # Reject bare labels like "Module 1" with no topic title
    stripped_prefix = re.sub(r"^(?:module|unit|section|lesson|chapter|week|topic)\s*\d*\s*[:\-–.]?\s*", "", low).strip()
    return len(stripped_prefix) >= 4

  for block in json_ld_blocks:
    if block.get("@type") == "Course":
      sections = block.get("syllabusSections")
      if isinstance(sections, list):
        names = [clean_space(str(s.get("name", ""))) for s in sections if isinstance(s, dict) and s.get("name")]
        clean_names = [n for n in names if len(n) >= 6 and n.lower() not in SYLLABUS_NOISE_EXACT]
        if clean_names:
          return clean_names[:10]

  modules: List[str] = []
  seen: Set[str] = set()
  for cand in parser.main_headings + parser.main_list_items:
    if _is_valid_module(cand):
      low = cand.lower()
      if low not in seen:
        seen.add(low)
        modules.append(cand)
    if len(modules) >= 8:
      break
  return modules


def extract_city_matching_address(
  city: Optional[str],
  json_ld_blocks: List[Dict[str, Any]],
  all_text_chunks: List[str],
) -> Optional[str]:
  """Returns branch address matching `city` if explicitly shown; otherwise None."""
  if not city or city == "Online":
    return None

  city_tokens = [city.lower()]
  for canonical, aliases in CANONICAL_CITIES:
    if canonical.lower() == city.lower():
      city_tokens.extend(aliases)
      break

  def _matches_city(addr_text: str) -> bool:
    low = addr_text.lower()
    return any(re.search(rf"\b{re.escape(tok)}\b", low) for tok in city_tokens)

  for block in json_ld_blocks:
    addr_obj = block.get("address")
    addr_list = addr_obj if isinstance(addr_obj, list) else ([addr_obj] if isinstance(addr_obj, dict) else [])
    for addr in addr_list:
      if not isinstance(addr, dict):
        continue
      parts = [str(addr.get(k, "")).strip() for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode") if addr.get(k)]
      joined = ", ".join(parts)
      if joined and _matches_city(joined):
        return joined[:220]

  # Inspect concise address-like text chunks containing a 6-digit Indian PIN code or street indicators
  for chunk in all_text_chunks:
    if 20 <= len(chunk) <= 220 and _matches_city(chunk):
      if re.search(r"\b\d{6}\b", chunk) or any(w in chunk.lower() for w in ("road", "floor", "nagar", "street", "sector", "phase", "plot", "avenue", "circle", "layout")):
        return chunk
  return None


def extract_institute_course(
  html_text: str,
  source_url: str,
  institute_name: str,
  base_url: str,
  checked_date: str,
  course_id: str,
) -> Optional[Dict[str, Any]]:
  parser = _PageTextParser()
  parser.feed(html_text)
  main_text = " ".join(parser.main_text_chunks)
  all_text = " ".join(parser.all_text_chunks)
  json_ld = extract_json_ld_blocks(html_text)

  title: Optional[str] = None
  jsonld_desc: Optional[str] = None
  for block in json_ld:
    if block.get("@type") in ("Course", "Product", "EducationEvent"):
      cand = clean_space(str(block.get("name", "")))
      if cand and cand.lower() not in (institute_name.lower(), "error", "not found"):
        title = cand
      if block.get("description") and not jsonld_desc:
        jsonld_desc = clean_space(str(block["description"]))
      if title:
        break

  if not title:
    h1 = clean_space(" ".join(parser.h1_parts))
    if h1 and len(h1) <= 130 and h1.lower() != institute_name.lower():
      title = h1
  if not title:
    t_raw = clean_space(" ".join(parser.title_parts))
    if t_raw:
      cand = t_raw.split("|")[0].split(" - ")[0].strip()
      if cand.lower() != institute_name.lower():
        title = cand

  if (
    not title
    or len(title) < 6
    or len(title) > 130
    or title.lower() in ("error", "404", "not found", "page not found", institute_name.lower())
    or title.lower().startswith(f"{institute_name.lower()} offers")
  ):
    return None

  if title.lower().startswith("e-brochure"):
    title = title[len("e-brochure") :].strip(" :-")

  # Strictly prefer meta description, capped at 300 chars (never full page text)
  description = truncate_description(parser.meta_description or jsonld_desc, MAX_DESCRIPTION_CHARS)

  mode = infer_learning_mode(main_text, title, source_url, json_ld)
  city = infer_city_from_title_or_url(title, source_url, mode)
  fee_inr = extract_fee_inr(main_text, json_ld)
  duration_weeks, duration_label = extract_duration(main_text, json_ld)
  syllabus = extract_syllabus(parser, json_ld)

  low_main = main_text.lower()
  has_cert = bool(re.search(r"\b(certificate|certification|diploma)\b", low_main))
  certification_status = "AVAILABLE" if has_cert else "NOT_STATED"

  has_placement = bool(
    re.search(
      r"\b(placement\s+assistance|placement\s+support|job\s+assistance|placement\s+cell|100%\s+placement|dedicated\s+placement|career\s+assistance)\b",
      low_main,
    )
  )
  placement_status = "AVAILABLE" if has_placement else "NOT_STATED"
  placement_details = "Placement support / assistance offered on official course page" if has_placement else None

  phone = parser.tel_links[0] if parser.tel_links else None
  if not phone:
    pm = re.search(r"(\+91[- ]?\d{10}|\b[6-9]\d{9}\b)", all_text)
    if pm:
      phone = pm.group(1)

  email = parser.mailto_links[0] if parser.mailto_links else None
  if not email:
    em = re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", all_text)
    if em:
      email = em.group(0)

  address = extract_city_matching_address(city, json_ld, parser.all_text_chunks)
  maps_query = f"{institute_name} {city}" if city and city != "Online" else None

  return {
    "id": course_id,
    "title": title,
    "instituteName": institute_name,
    "platformName": "Institute Website",
    "category": infer_category(title, source_url),
    "location": city,
    "learningMode": mode,
    "feeAmountInr": fee_inr,
    "currency": "INR",
    "durationWeeks": duration_weeks,
    "durationLabel": duration_label,
    "description": description,
    "imageUrl": parser.og_image,
    "syllabus": syllabus,
    "certificationDetails": certification_status,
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
    "verificationStatus": "AUTO_EXTRACTED",
    "googlePlaceId": None,
    "googleMapsUrl": f"https://www.google.com/maps/search/?api=1&query={quote_plus(maps_query)}" if maps_query else None,
    "verifiedRating": None,
    "isFeatured": False,
  }


def _looks_like_course_url(url: str) -> bool:
  parsed = urlparse(url)
  low = url.lower()
  path = parsed.path.lower()
  if any(path.endswith(ext) for ext in SKIP_EXTENSIONS):
    return False
  if any(bad in low for bad in NON_COURSE_URL_FRAGMENTS):
    return False
  if path in ("", "/"):
    return False
  return any(hint in low for hint in COURSE_URL_HINTS)


def parse_sitemap_urls(
  sitemap_url: str,
  robots: RobotsCompliance,
  deadline: float,
  diagnostics: List[Dict[str, Any]],
  source_label: str,
  visited_sitemaps: Optional[Set[str]] = None,
  depth: int = 0,
  url_filter_fn: Any = _looks_like_course_url,
) -> List[str]:
  if visited_sitemaps is None:
    visited_sitemaps = set()
  norm = normalize_url_key(sitemap_url)
  if norm in visited_sitemaps or depth > MAX_SITEMAP_DEPTH or time.monotonic() >= deadline:
    return []
  visited_sitemaps.add(norm)

  res = polite_get(sitemap_url, robots)
  if not res.text:
    print(f"[{source_label}] GET {sitemap_url} -> HTTP {res.http_status} | sitemap skipped | error={res.error}")
    diagnostics.append(
      {"source": source_label, "url": sitemap_url, "httpStatus": res.http_status, "coursesFound": 0, "error": res.error}
    )
    return []

  try:
    root = ET.fromstring(res.text)
  except ET.ParseError as exc:
    msg = f"XML ParseError: {exc}"
    print(f"[{source_label}] GET {sitemap_url} -> HTTP {res.http_status} | invalid XML | error={msg}")
    diagnostics.append(
      {"source": source_label, "url": sitemap_url, "httpStatus": res.http_status, "coursesFound": 0, "error": msg}
    )
    return []

  discovered: List[str] = []
  if "sitemapindex" in root.tag.lower():
    sub_urls = [e.text.strip() for e in root.iter() if e.tag.lower().endswith("loc") and e.text]
    skip_sub = (
      "post-sitemap",
      "blog-sitemap",
      "tag-sitemap",
      "category-sitemap",
      "author-sitemap",
      "attachment-sitemap",
      "image-sitemap",
      "video-sitemap",
      "news-sitemap",
    )
    filtered_subs = [u for u in sub_urls if not any(s in u.lower() for s in skip_sub)]
    print(f"[{source_label}] Sitemap index {sitemap_url} -> HTTP {res.http_status} | sub_sitemaps={len(filtered_subs)}")
    for sub in filtered_subs:
      if time.monotonic() >= deadline:
        break
      discovered.extend(
        parse_sitemap_urls(
          sub,
          robots=robots,
          deadline=deadline,
          diagnostics=diagnostics,
          source_label=source_label,
          visited_sitemaps=visited_sitemaps,
          depth=depth + 1,
          url_filter_fn=url_filter_fn,
        )
      )
  else:
    for elem in root.iter():
      if elem.tag.lower().endswith("loc") and elem.text:
        loc = elem.text.strip()
        if url_filter_fn(loc):
          discovered.append(loc)
    print(f"[{source_label}] Sitemap {sitemap_url} -> HTTP {res.http_status} | matched_urls={len(discovered)}")
  return discovered


def crawl_nptel_catalog(
  robots: RobotsCompliance,
  checked_date: str,
  deadline: float,
  diagnostics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
  """Collects courses from NPTEL official public endpoints/explorer with full HTTP diagnostics."""
  source_name = "NPTEL / SWAYAM"
  out: List[Dict[str, Any]] = []

  # 1. Official JSON endpoints
  inst_map: Dict[str, str] = {}
  inst_res = polite_get("https://nptel.ac.in/assets/institute.json", robots)
  if inst_res.text:
    try:
      inst_parsed = json.loads(inst_res.text)
      inst_list = inst_parsed if isinstance(inst_parsed, list) else inst_parsed.get("data", [])
      for item in inst_list:
        if isinstance(item, dict):
          iid = str(item.get("inst_id") or item.get("id") or "").strip()
          iname = str(item.get("institute_name") or item.get("name") or "").strip()
          if iid and iname:
            inst_map[iid] = iname
    except Exception:
      pass

  for json_url in ("https://nptel.ac.in/assets/course.json", "https://nptel.ac.in/noc/noc_courses.json"):
    if time.monotonic() >= deadline:
      break
    res = polite_get(json_url, robots)
    if not res.text:
      print(f"[{source_name}] GET {json_url} -> HTTP {res.http_status} | courses=0 | error={res.error}")
      diagnostics.append({"source": source_name, "url": json_url, "httpStatus": res.http_status, "coursesFound": 0, "error": res.error})
      continue

    found_here = 0
    try:
      parsed = json.loads(res.text)
      items = parsed if isinstance(parsed, list) else (parsed.get("data") or parsed.get("courses") or [])
      for item in items:
        if not isinstance(item, dict):
          continue
        title = clean_space(str(item.get("title") or item.get("course_name") or item.get("name") or ""))
        cid = str(item.get("course_id") or item.get("nc_code") or item.get("id") or "").strip()
        if not title or not cid:
          continue
        discipline = clean_space(str(item.get("discipline") or item.get("category") or ""))
        inst_id = str(item.get("inst_id") or "").strip()
        institute = clean_space(str(item.get("institute_name") or item.get("institute") or inst_map.get(inst_id) or "IIT / NPTEL"))
        dur_raw = str(item.get("duration") or "").strip()
        dur_m = re.search(r"(\d+)", dur_raw)
        weeks = int(dur_m.group(1)) if dur_m else None
        source_url = str(item.get("url") or "").strip()
        if not source_url.startswith("https://"):
          source_url = f"https://nptel.ac.in/courses/{cid}"

        coordinator = clean_space(str(item.get("coordinator") or item.get("professor") or ""))
        desc = truncate_description(
          f"NPTEL online course from {institute}."
          + (f" Coordinator: {coordinator}." if coordinator else "")
          + (f" Discipline: {discipline}." if discipline else ""),
          MAX_DESCRIPTION_CHARS,
        )
        out.append(
          {
            "id": f"nptel-{cid}",
            "title": title,
            "instituteName": institute,
            "platformName": "NPTEL / SWAYAM",
            "category": infer_category(f"{title} {discipline}", source_url),
            "location": "Online",
            "learningMode": "ONLINE",
            "feeAmountInr": 0,
            "currency": "INR",
            "durationWeeks": weeks,
            "durationLabel": f"{weeks} weeks" if weeks else None,
            "description": desc,
            "imageUrl": None,
            "syllabus": [],
            "certificationDetails": "AVAILABLE",
            "placementAssistance": "NOT_STATED",
            "placementDetails": None,
            "contact": {"address": None, "phone": None, "email": None, "officialUrl": "https://nptel.ac.in"},
            "sourceUrl": source_url,
            "lastVerifiedDate": checked_date,
            "verificationStatus": "AUTO_EXTRACTED",
            "googlePlaceId": None,
            "googleMapsUrl": None,
            "verifiedRating": None,
            "isFeatured": False,
          }
        )
        found_here += 1
      print(f"[{source_name}] GET {json_url} -> HTTP {res.http_status} | courses={found_here} | error=None")
      diagnostics.append({"source": source_name, "url": json_url, "httpStatus": res.http_status, "coursesFound": found_here, "error": None})
    except Exception as exc:
      err = f"JSON parse error: {exc}"
      print(f"[{source_name}] GET {json_url} -> HTTP {res.http_status} | courses=0 | error={err}")
      diagnostics.append({"source": source_name, "url": json_url, "httpStatus": res.http_status, "coursesFound": 0, "error": err})

  # 2. If JSON endpoints failed/empty, crawl NPTEL explorer & archive & sitemaps politely
  if not out and time.monotonic() < deadline:
    for page_url in ("https://onlinecourses.nptel.ac.in/explorer", "https://archive.nptel.ac.in/noc/", "https://archive.nptel.ac.in/course.html"):
      if time.monotonic() >= deadline:
        break
      res = polite_get(page_url, robots)
      if not res.text:
        print(f"[{source_name}] GET {page_url} -> HTTP {res.http_status} | courses=0 | error={res.error}")
        diagnostics.append({"source": source_name, "url": page_url, "httpStatus": res.http_status, "coursesFound": 0, "error": res.error})
        continue

      parser = _PageTextParser()
      parser.feed(res.text)
      found_here = 0
      for href, text in parser.links:
        abs_url = urljoin(res.url, href)
        low_abs = abs_url.lower()
        low_txt = text.lower()
        if not abs_url.startswith("https://") or len(text) < 8 or len(text) > 120:
          continue
        if any(bad in low_txt for bad in ("local chapter", "about nptel", "contact", "faq", "privacy", "terms", "login", "sign in", "announcement")):
          continue
        if (re.search(r"/noc\d+", low_abs) or "/courses/" in low_abs or "/preview" in low_abs) and not any(b in low_abs for b in NON_COURSE_URL_FRAGMENTS):
          digest = hashlib.sha1(abs_url.encode("utf-8")).hexdigest()[:8]
          out.append(
            {
              "id": f"nptel-{digest}",
              "title": text,
              "instituteName": "NPTEL / IITs & IISc",
              "platformName": "NPTEL / SWAYAM",
              "category": infer_category(text, abs_url),
              "location": "Online",
              "learningMode": "ONLINE",
              "feeAmountInr": 0,
              "currency": "INR",
              "durationWeeks": None,
              "durationLabel": None,
              "description": None,
              "imageUrl": None,
              "syllabus": [],
              "certificationDetails": "AVAILABLE",
              "placementAssistance": "NOT_STATED",
              "placementDetails": None,
              "contact": {"address": None, "phone": None, "email": None, "officialUrl": "https://nptel.ac.in"},
              "sourceUrl": abs_url,
              "lastVerifiedDate": checked_date,
              "verificationStatus": "AUTO_EXTRACTED",
              "googlePlaceId": None,
              "googleMapsUrl": None,
              "verifiedRating": None,
              "isFeatured": False,
            }
          )
          found_here += 1
      print(f"[{source_name}] GET {page_url} -> HTTP {res.http_status} | courses={found_here} | error=None")
      diagnostics.append({"source": source_name, "url": page_url, "httpStatus": res.http_status, "coursesFound": found_here, "error": None})

    # Also check any NPTEL sitemap
    if not out and time.monotonic() < deadline:
      sm_candidates = list(dict.fromkeys(robots.get_sitemaps("https://nptel.ac.in/") + ["https://nptel.ac.in/sitemap.xml"]))
      for sm in sm_candidates:
        urls = parse_sitemap_urls(sm, robots, deadline, diagnostics, source_name)
        found_sm = 0
        for u in urls:
          if time.monotonic() >= deadline:
            break
          page_res = polite_get(u, robots)
          if not page_res.text:
            continue
          digest = hashlib.sha1(u.encode("utf-8")).hexdigest()[:8]
          c = extract_institute_course(page_res.text, u, "NPTEL / IITs & IISc", "https://nptel.ac.in", checked_date, f"nptel-{digest}")
          if c:
            c["platformName"] = "NPTEL / SWAYAM"
            c["learningMode"] = "ONLINE"
            c["location"] = "Online"
            c["feeAmountInr"] = 0
            out.append(c)
            found_sm += 1
        if found_sm:
          diagnostics.append({"source": source_name, "url": sm, "httpStatus": 200, "coursesFound": found_sm, "error": None})
  return out


def crawl_edx_catalog(
  robots: RobotsCompliance,
  checked_date: str,
  deadline: float,
  diagnostics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
  """Collects courses from edX via permitted RSS, XML sitemaps, or HTML sitemap with explicit logs."""
  source_name = "edX"
  out: List[Dict[str, Any]] = []

  # 1. Try edX RSS feed if allowed
  rss_url = "https://www.edx.org/api/v2/report/course-feed/rss"
  rss_res = polite_get(rss_url, robots)
  if rss_res.text:
    try:
      root = ET.fromstring(rss_res.text)
      found_rss = 0
      for item in root.findall(".//item"):
        title = clean_space(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        desc = truncate_description(re.sub(r"<[^>]+>", " ", item.findtext("description") or ""), MAX_DESCRIPTION_CHARS)
        if not title or not link.startswith("https://"):
          continue
        digest = hashlib.sha1(link.encode("utf-8")).hexdigest()[:8]
        out.append(
          {
            "id": f"edx-{digest}",
            "title": title,
            "instituteName": "edX",
            "platformName": "edX",
            "category": infer_category(title, link),
            "location": "Online",
            "learningMode": "ONLINE",
            "feeAmountInr": None,
            "currency": "INR",
            "durationWeeks": None,
            "durationLabel": None,
            "description": desc,
            "imageUrl": None,
            "syllabus": [],
            "certificationDetails": "AVAILABLE",
            "placementAssistance": "NOT_STATED",
            "placementDetails": None,
            "contact": {"address": None, "phone": None, "email": None, "officialUrl": "https://www.edx.org"},
            "sourceUrl": link,
            "lastVerifiedDate": checked_date,
            "verificationStatus": "AUTO_EXTRACTED",
            "googlePlaceId": None,
            "googleMapsUrl": None,
            "verifiedRating": None,
            "isFeatured": False,
          }
        )
        found_rss += 1
      print(f"[{source_name}] GET {rss_url} -> HTTP {rss_res.http_status} | courses={found_rss} | error=None")
      diagnostics.append({"source": source_name, "url": rss_url, "httpStatus": rss_res.http_status, "coursesFound": found_rss, "error": None})
    except ET.ParseError as exc:
      msg = f"XML ParseError: {exc}"
      print(f"[{source_name}] GET {rss_url} -> HTTP {rss_res.http_status} | courses=0 | error={msg}")
      diagnostics.append({"source": source_name, "url": rss_url, "httpStatus": rss_res.http_status, "coursesFound": 0, "error": msg})
  else:
    print(f"[{source_name}] GET {rss_url} -> HTTP {rss_res.http_status} | courses=0 | error={rss_res.error}")
    diagnostics.append({"source": source_name, "url": rss_url, "httpStatus": rss_res.http_status, "coursesFound": 0, "error": rss_res.error})

  # 2. Fallback to edX sitemaps (from robots.txt + /sitemap.xml) & HTML /sitemap
  if not out and time.monotonic() < deadline:
    def _is_edx_course(u: str) -> bool:
      parsed_u = urlparse(u)
      low = u.lower()
      parts = [p for p in parsed_u.path.split("/") if p]
      is_course_path = ("/course/" in low) or ("/learn/" in low and len(parts) >= 3)
      return is_course_path and not any(b in low for b in NON_COURSE_URL_FRAGMENTS)

    candidate_urls: List[str] = []
    edx_sitemaps = list(dict.fromkeys(robots.get_sitemaps("https://www.edx.org/") + ["https://www.edx.org/sitemap.xml"]))
    for sm in edx_sitemaps:
      if time.monotonic() >= deadline:
        break
      candidate_urls.extend(
        parse_sitemap_urls(sm, robots, deadline, diagnostics, source_name, url_filter_fn=_is_edx_course)
      )

    if not candidate_urls and time.monotonic() < deadline:
      html_sm_res = polite_get("https://www.edx.org/sitemap", robots)
      if html_sm_res.text:
        p = _PageTextParser()
        p.feed(html_sm_res.text)
        for href, _ in p.links:
          abs_url = urljoin("https://www.edx.org", href)
          if abs_url.startswith("https://www.edx.org/") and _is_edx_course(abs_url):
            candidate_urls.append(abs_url)
        print(f"[{source_name}] GET https://www.edx.org/sitemap -> HTTP {html_sm_res.http_status} | links={len(candidate_urls)}")
      else:
        print(f"[{source_name}] GET https://www.edx.org/sitemap -> HTTP {html_sm_res.http_status} | courses=0 | error={html_sm_res.error}")
        diagnostics.append({"source": source_name, "url": "https://www.edx.org/sitemap", "httpStatus": html_sm_res.http_status, "coursesFound": 0, "error": html_sm_res.error})

    seen_edx: Set[str] = set()
    found_pages = 0
    for url in candidate_urls:
      if time.monotonic() >= deadline:
        break
      nk = normalize_url_key(url)
      if nk in seen_edx:
        continue
      seen_edx.add(nk)
      res = polite_get(url, robots)
      if not res.text:
        continue
      digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
      c = extract_institute_course(res.text, url, "edX", "https://www.edx.org", checked_date, f"edx-{digest}")
      if c:
        c["platformName"] = "edX"
        c["learningMode"] = "ONLINE"
        c["location"] = "Online"
        c["contact"]["address"] = None
        c["googleMapsUrl"] = None
        out.append(c)
        found_pages += 1
    if candidate_urls:
      diagnostics.append({"source": source_name, "url": "https://www.edx.org/sitemap.xml", "httpStatus": 200 if found_pages else None, "coursesFound": found_pages, "error": None if found_pages else "No edX course pages extracted"})
  return out


def crawl_freecodecamp_catalog(
  robots: RobotsCompliance,
  checked_date: str,
  deadline: float,
  diagnostics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
  """Reads freeCodeCamp's MIT/BSD-open-source curriculum manifest from GitHub."""
  source_name = "freeCodeCamp"
  curr_url = "https://raw.githubusercontent.com/freeCodeCamp/freeCodeCamp/main/curriculum/structure/curriculum.json"
  intro_url = "https://raw.githubusercontent.com/freeCodeCamp/freeCodeCamp/main/client/i18n/locales/english/intro.json"
  if time.monotonic() >= deadline:
    return []

  curr_res = polite_get(curr_url, robots)
  if not curr_res.text:
    print(f"[{source_name}] GET {curr_url} -> HTTP {curr_res.http_status} | courses=0 | error={curr_res.error}")
    diagnostics.append({"source": source_name, "url": curr_url, "httpStatus": curr_res.http_status, "coursesFound": 0, "error": curr_res.error})
    return []

  intro_data: Dict[str, Any] = {}
  intro_res = polite_get(intro_url, robots)
  if intro_res.text:
    try:
      intro_data = json.loads(intro_res.text)
    except Exception:
      pass

  out: List[Dict[str, Any]] = []
  try:
    curr_data = json.loads(curr_res.text)
    superblocks = curr_data if isinstance(curr_data, dict) else {}
    for sb_key, sb_val in superblocks.items():
      if not isinstance(sb_val, dict):
        continue
      intro_entry = intro_data.get(sb_key, {}) if isinstance(intro_data, dict) else {}
      title = clean_space(str(intro_entry.get("title") or sb_key.replace("-", " ").title()))
      intro_lines = intro_entry.get("intro")
      desc_raw = " ".join(str(x) for x in intro_lines) if isinstance(intro_lines, list) else str(intro_lines or "")
      desc = truncate_description(desc_raw, MAX_DESCRIPTION_CHARS)
      blocks = sb_val.get("blocks", []) if isinstance(sb_val.get("blocks"), list) else []
      syllabus = [b.replace("-", " ").title() for b in blocks[:8] if isinstance(b, str)]
      src_url = f"https://www.freecodecamp.org/learn/{sb_key}/"
      out.append(
        {
          "id": f"fcc-{sb_key}",
          "title": title,
          "instituteName": "freeCodeCamp",
          "platformName": "freeCodeCamp",
          "category": infer_category(title, src_url),
          "location": "Online",
          "learningMode": "ONLINE",
          "feeAmountInr": 0,
          "currency": "INR",
          "durationWeeks": None,
          "durationLabel": None,
          "description": desc,
          "imageUrl": None,
          "syllabus": syllabus,
          "certificationDetails": "AVAILABLE",
          "placementAssistance": "NOT_STATED",
          "placementDetails": None,
          "contact": {"address": None, "phone": None, "email": None, "officialUrl": "https://www.freecodecamp.org"},
          "sourceUrl": src_url,
          "lastVerifiedDate": checked_date,
          "verificationStatus": "AUTO_EXTRACTED",
          "googlePlaceId": None,
          "googleMapsUrl": None,
          "verifiedRating": None,
          "isFeatured": False,
        }
      )
    print(f"[{source_name}] GET {curr_url} -> HTTP {curr_res.http_status} | courses={len(out)} | error=None")
    diagnostics.append({"source": source_name, "url": curr_url, "httpStatus": curr_res.http_status, "coursesFound": len(out), "error": None})
  except Exception as exc:
    err = f"JSON parse error: {exc}"
    print(f"[{source_name}] GET {curr_url} -> HTTP {curr_res.http_status} | courses=0 | error={err}")
    diagnostics.append({"source": source_name, "url": curr_url, "httpStatus": curr_res.http_status, "coursesFound": 0, "error": err})
  return out


def crawl_google_ml(
  robots: RobotsCompliance,
  checked_date: str,
  deadline: float,
  diagnostics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
  """Collects free Google Machine Learning Education courses if permitted by robots.txt."""
  source_name = "Google ML Education"
  seed = "https://developers.google.com/machine-learning/crash-course"
  if time.monotonic() >= deadline:
    return []
  res = polite_get(seed, robots)
  if not res.text:
    print(f"[{source_name}] GET {seed} -> HTTP {res.http_status} | courses=0 | error={res.error}")
    diagnostics.append({"source": source_name, "url": seed, "httpStatus": res.http_status, "coursesFound": 0, "error": res.error})
    return []
  c = extract_institute_course(res.text, seed, "Google Developers", "https://developers.google.com", checked_date, "google-ml-crash-course")
  if not c:
    diagnostics.append({"source": source_name, "url": seed, "httpStatus": res.http_status, "coursesFound": 0, "error": "Failed to extract course fields"})
    return []
  c["platformName"] = "Google Developers"
  c["learningMode"] = "ONLINE"
  c["location"] = "Online"
  c["feeAmountInr"] = 0
  c["contact"]["address"] = None
  c["googleMapsUrl"] = None
  print(f"[{source_name}] GET {seed} -> HTTP {res.http_status} | courses=1 | error=None")
  diagnostics.append({"source": source_name, "url": seed, "httpStatus": res.http_status, "coursesFound": 1, "error": None})
  return [c]


def crawl_kaggle_learn(
  robots: RobotsCompliance,
  checked_date: str,
  deadline: float,
  diagnostics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
  """Collects free Kaggle Learn micro-courses if permitted by robots.txt."""
  source_name = "Kaggle Learn"
  url = "https://www.kaggle.com/learn"
  if time.monotonic() >= deadline:
    return []
  res = polite_get(url, robots)
  if not res.text:
    print(f"[{source_name}] GET {url} -> HTTP {res.http_status} | courses=0 | error={res.error}")
    diagnostics.append({"source": source_name, "url": url, "httpStatus": res.http_status, "coursesFound": 0, "error": res.error})
    return []

  parser = _PageTextParser()
  parser.feed(res.text)
  out: List[Dict[str, Any]] = []
  seen: Set[str] = set()
  for href, txt in parser.links:
    abs_url = urljoin("https://www.kaggle.com", href)
    if "/learn/" in abs_url and len(txt) >= 3 and len(txt) <= 80:
      nk = normalize_url_key(abs_url)
      if nk in seen:
        continue
      seen.add(nk)
      slug = abs_url.rstrip("/").split("/")[-1]
      out.append(
        {
          "id": f"kaggle-{slug}",
          "title": txt,
          "instituteName": "Kaggle",
          "platformName": "Kaggle Learn",
          "category": infer_category(txt, abs_url),
          "location": "Online",
          "learningMode": "ONLINE",
          "feeAmountInr": 0,
          "currency": "INR",
          "durationWeeks": None,
          "durationLabel": None,
          "description": None,
          "imageUrl": None,
          "syllabus": [],
          "certificationDetails": "AVAILABLE",
          "placementAssistance": "NOT_STATED",
          "placementDetails": None,
          "contact": {"address": None, "phone": None, "email": None, "officialUrl": "https://www.kaggle.com/learn"},
          "sourceUrl": abs_url,
          "lastVerifiedDate": checked_date,
          "verificationStatus": "AUTO_EXTRACTED",
          "googlePlaceId": None,
          "googleMapsUrl": None,
          "verifiedRating": None,
          "isFeatured": False,
        }
      )
  print(f"[{source_name}] GET {url} -> HTTP {res.http_status} | courses={len(out)} | error=None")
  diagnostics.append({"source": source_name, "url": url, "httpStatus": res.http_status, "coursesFound": len(out), "error": None if out else "No Kaggle Learn links rendered in static HTML"})
  return out


def crawl_indian_institutes(
  seeds_data: Dict[str, Any],
  robots: RobotsCompliance,
  checked_date: str,
  deadline: float,
  diagnostics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
  """Crawls all permitted seed & sitemap course URLs round-robin across institutes (uncapped, 60m budget)."""
  inst_states: List[Dict[str, Any]] = []
  for inst in seeds_data.get("institutes", []):
    if time.monotonic() >= deadline:
      break
    inst_id = inst["id"]
    inst_name = inst["instituteName"]
    base_url = inst["baseUrl"]

    candidates: List[str] = list(inst.get("seedUrls", []))
    sitemaps = list(dict.fromkeys(list(inst.get("sitemapUrls", [])) + robots.get_sitemaps(base_url)))
    for sm in sitemaps:
      if time.monotonic() >= deadline:
        break
      for sm_url in parse_sitemap_urls(sm, robots, deadline, diagnostics, inst_name):
        if sm_url not in candidates:
          candidates.append(sm_url)

    inst_states.append(
      {
        "id": inst_id,
        "name": inst_name,
        "baseUrl": base_url,
        "candidates": candidates,
        "idx": 0,
        "extracted": 0,
        "failed": 0,
        "last_error": None,
        "last_status": None,
      }
    )

  courses: List[Dict[str, Any]] = []
  seen_urls: Set[str] = set()

  while time.monotonic() < deadline:
    progressed = False
    for st in inst_states:
      if time.monotonic() >= deadline:
        break
      while st["idx"] < len(st["candidates"]):
        url = st["candidates"][st["idx"]]
        st["idx"] += 1
        norm_url = normalize_url_key(url)
        if norm_url in seen_urls:
          continue
        progressed = True
        res = polite_get(url, robots)
        st["last_status"] = res.http_status
        if not res.text:
          st["failed"] += 1
          st["last_error"] = res.error
          break
        final_norm = normalize_url_key(res.url)
        if final_norm in seen_urls:
          break
        digest = hashlib.sha1(final_norm.encode("utf-8")).hexdigest()[:8]
        course = extract_institute_course(
          html_text=res.text,
          source_url=res.url,
          institute_name=st["name"],
          base_url=st["baseUrl"],
          checked_date=checked_date,
          course_id=f"{st['id']}-{digest}",
        )
        if course is not None:
          seen_urls.add(norm_url)
          seen_urls.add(final_norm)
          courses.append(course)
          st["extracted"] += 1
        break
    if not progressed:
      break

  if time.monotonic() >= deadline:
    print("[TIME_CAP] 60-minute crawl budget reached; finalizing crawled courses cleanly.")

  for st in inst_states:
    print(
      f"[{st['name']}] base={st['baseUrl']} | candidates={len(st['candidates'])} | "
      f"visited={st['idx']} | courses={st['extracted']} | failed_fetches={st['failed']}"
      + (f" | last_error={st['last_error']}" if st["extracted"] == 0 and st["last_error"] else "")
    )
    diagnostics.append(
      {
        "source": st["name"],
        "url": st["baseUrl"],
        "httpStatus": st["last_status"],
        "coursesFound": st["extracted"],
        "error": st["last_error"] if st["extracted"] == 0 else None,
      }
    )
  return courses


def dedupe_courses(courses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
  seen_keys: Set[Tuple[str, str, str]] = set()
  seen_urls: Set[str] = set()
  unique: List[Dict[str, Any]] = []
  for course in courses:
    url = str(course.get("sourceUrl") or "").strip()
    if not url.startswith(("https://", "http://")):
      continue
    norm_url = normalize_url_key(url)
    norm_title = re.sub(r"[^a-z0-9]+", " ", str(course.get("title", "")).lower()).strip()
    norm_inst = re.sub(r"[^a-z0-9]+", " ", str(course.get("instituteName", "")).lower()).strip()
    norm_loc = str(course.get("location") or "").lower().strip()
    key = (norm_title, norm_inst, norm_loc)
    if key in seen_keys or norm_url in seen_urls:
      continue
    seen_keys.add(key)
    seen_urls.add(norm_url)
    unique.append(course)
  return unique


def build_crawl_report(
  courses: List[Dict[str, Any]],
  crawled_count: int,
  feed_count: int,
  feed_counts_per_source: Dict[str, int],
  diagnostics: List[Dict[str, Any]],
  runtime_seconds: float,
  timed_out: bool,
) -> Dict[str, Any]:
  courses_per_source: Counter[str] = Counter()
  courses_per_city: Counter[str] = Counter()
  courses_per_category: Counter[str] = Counter()
  null_fees = 0
  null_durations = 0
  null_modes = 0

  for c in courses:
    if c.get("verificationStatus") == "PROVIDER_FEED":
      src_label = f"Feed: {c.get('platformName') or 'Affiliate'}"
    else:
      src_label = c.get("platformName")
      if src_label == "Institute Website" or not src_label:
        src_label = c.get("instituteName") or "Unknown"
    courses_per_source[src_label] += 1
    courses_per_city[c.get("location") or "Unspecified"] += 1
    courses_per_category[c.get("category") or "UNKNOWN"] += 1
    if c.get("feeAmountInr") is None and c.get("price") is None:
      null_fees += 1
    if not c.get("durationLabel") and c.get("durationWeeks") is None:
      null_durations += 1
    if not c.get("learningMode"):
      null_modes += 1

  for k in feed_counts_per_source:
    courses_per_source.setdefault(k, 0)

  failed_sources = [d for d in diagnostics if d.get("error") and d.get("coursesFound", 0) == 0]

  return {
    "generatedAt": datetime.now(timezone.utc).isoformat(),
    "runtimeSeconds": round(runtime_seconds, 2),
    "timedOut": timed_out,
    "totalCourses": len(courses),
    "crawledCourses": crawled_count,
    "feedCourses": feed_count,
    "coursesPerSource": dict(sorted(courses_per_source.items())),
    "coursesPerCity": dict(sorted(courses_per_city.items())),
    "coursesPerCategory": dict(sorted(courses_per_category.items())),
    "nullFeesCount": null_fees,
    "nullDurationsCount": null_durations,
    "nullLearningModeCount": null_modes,
    "failedSources": failed_sources,
    "sourceDiagnostics": diagnostics,
  }


def run_crawl(
  seeds_path: Path,
  docs_output_path: Path,
  report_output_path: Path,
  feeds_dir: Path,
  max_run_seconds: int = MAX_RUN_SECONDS,
) -> Dict[str, Any]:
  started_at = time.monotonic()
  deadline = started_at + max(60, max_run_seconds - SAVE_BUFFER_SECONDS)
  robots = RobotsCompliance(user_agent=USER_AGENT, min_delay=DEFAULT_REQUEST_DELAY_SECONDS)
  checked_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

  seeds_data = json.loads(seeds_path.read_text(encoding="utf-8"))
  diagnostics: List[Dict[str, Any]] = []
  crawled_raw: List[Dict[str, Any]] = []

  # Run public catalogs from seeds.json
  catalog_handlers = {
    "nptel": crawl_nptel_catalog,
    "edx": crawl_edx_catalog,
    "freecodecamp": crawl_freecodecamp_catalog,
    "google_ml": crawl_google_ml,
    "kaggle_learn": crawl_kaggle_learn,
  }
  for cat_cfg in seeds_data.get("publicCatalogs", []):
    if not cat_cfg.get("enabled", True):
      continue
    if time.monotonic() >= deadline:
      break
    ctype = cat_cfg.get("type", "")
    handler = catalog_handlers.get(ctype)
    if handler:
      crawled_raw.extend(handler(robots, checked_date, deadline, diagnostics))

  # Crawl all permitted Indian institute sitemaps + seeds
  crawled_raw.extend(crawl_indian_institutes(seeds_data, robots, checked_date, deadline, diagnostics))

  # Load official affiliate feeds (Coursera / Udemy CSV or XML from feeds/) without scraping
  feed_courses, feed_counts, feed_errors = load_affiliate_feeds(feeds_dir, checked_date)
  diagnostics.extend(feed_errors)

  merged_courses = dedupe_courses(crawled_raw + feed_courses)
  crawled_count = sum(1 for c in merged_courses if c.get("verificationStatus") != "PROVIDER_FEED")
  feed_count = sum(1 for c in merged_courses if c.get("verificationStatus") == "PROVIDER_FEED")

  if not merged_courses and docs_output_path.exists():
    print("WARN: Zero courses fetched in this run; preserving existing docs/courses.json.")
    existing = json.loads(docs_output_path.read_text(encoding="utf-8"))
    report = build_crawl_report(
      existing.get("courses", []),
      crawled_count=0,
      feed_count=0,
      feed_counts_per_source=feed_counts,
      diagnostics=diagnostics,
      runtime_seconds=time.monotonic() - started_at,
      timed_out=time.monotonic() >= deadline,
    )
    report_output_path.parent.mkdir(parents=True, exist_ok=True)
    report_output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return existing

  # Mark up to 8 featured courses across distinct categories
  featured_cats: Set[str] = set()
  for course in merged_courses:
    cat = str(course["category"])
    if cat not in featured_cats:
      course["isFeatured"] = True
      featured_cats.add(cat)
    if len(featured_cats) >= 8:
      break

  locations = ["All Locations"] + sorted({str(c["location"]) for c in merged_courses if c.get("location")})
  payload = {
    "schemaVersion": 1,
    "generatedAt": datetime.now(timezone.utc).isoformat(),
    "sourcePolicy": "Permitted public catalogs, sitemaps, robots.txt-compliant institute pages, and official affiliate feeds; missing fields are null.",
    "locations": locations,
    "courses": merged_courses,
  }

  docs_output_path.parent.mkdir(parents=True, exist_ok=True)
  docs_output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

  runtime = time.monotonic() - started_at
  report = build_crawl_report(
    merged_courses,
    crawled_count=crawled_count,
    feed_count=feed_count,
    feed_counts_per_source=feed_counts,
    diagnostics=diagnostics,
    runtime_seconds=runtime,
    timed_out=time.monotonic() >= deadline,
  )
  report_output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

  print(
    f"Published {len(merged_courses)} unique courses (crawled={crawled_count}, feeds={feed_count}) "
    f"in {runtime:.1f}s to {docs_output_path} and report to {report_output_path}"
  )
  return payload


if __name__ == "__main__":
  repo_root = Path(__file__).resolve().parents[1]
  run_crawl(
    seeds_path=Path(__file__).parent / "seeds.json",
    docs_output_path=repo_root / "docs" / "courses.json",
    report_output_path=repo_root / "docs" / "crawl_report.json",
    feeds_dir=repo_root / "feeds",
  )
