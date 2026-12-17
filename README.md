# CourseFinder — Zero-Cost Public Course Catalog & Android App

CourseFinder pairs a Kotlin + Jetpack Compose Android app with a free, automated Python catalog crawler hosted on **GitHub Actions + GitHub Pages**. There are **no paid APIs, no Cloud Billing, and no shared search quotas**.

---

## Architecture Overview

1. **GitHub Crawler (`crawler/crawl.py`)**: Runs daily via `.github/workflows/crawl.yml`, respects `robots.txt` + `Crawl-delay`, collects courses from permitted public catalogs and Indian training institute sitemaps, and commits `docs/courses.json`.
2. **GitHub Pages Hosting (`docs/courses.json`)**: Serves `courses.json` over HTTPS for free with zero rate limits for your users.
3. **Android App (`RemoteCourseDiscoverySource` + Room)**:
   - On launch, downloads `courses.json` at most **once every 24 hours** (plus **pull-to-refresh** anytime).
   - Stores courses locally in Room (`cached_courses` + `catalog_metadata`) for instant offline search, filtering, sorting, comparison, and bookmarks.
   - If the remote download fails or isn't configured yet, falls back to cached Room courses, then to the bundled 33-course fallback (`app/src/main/assets/courses.json`).

---

## Step-by-Step GitHub Pages Setup

### 1. Push This Repository to GitHub
Create a **public GitHub repository** (e.g., `coursefinder`) and push this project to the `main` branch.

### 2. Enable GitHub Actions Write Permissions
1. Open your repository on GitHub and go to **Settings → Actions → General**.
2. Scroll to **Workflow permissions**.
3. Select **Read and write permissions** and click **Save**.
4. Go to **Actions → Crawl Public Course Catalog → Run workflow** to run the crawler manually the first time. It will update and commit `docs/courses.json`.

### 3. Enable GitHub Pages on `/docs`
1. Go to **Settings → Pages**.
2. Under **Build and deployment → Source**, choose **Deploy from a branch**.
3. Select Branch **`main`** and folder **`/docs`**, then click **Save**.
4. Wait ~1–2 minutes until GitHub displays your live URL, e.g.:
   `https://<your-github-username>.github.io/<your-repo-name>/courses.json`

### 4. Connect the Android App to Your Catalog URL
Open `app/src/main/java/com/example/data/remote/CatalogFeedConfig.kt` and set the single constant:

```kotlin
const val REMOTE_CATALOG_URL: String =
  "https://<your-github-username>.github.io/<your-repo-name>/courses.json"
```

Rebuild and launch the app. Both Home and Search screens will display:
`Catalog updated: YYYY-MM-DD • N courses`
and support pull-to-refresh!

---

## Permitted vs. Excluded Sources

### Included (Permitted & Zero-Cost)
- **NPTEL (`nptel.ac.in`)**: Official public frontend catalog JSON (`assets/course.json`, `assets/institute.json`), gated by `robots.txt`.
- **edX (`www.edx.org`)**: Official public course RSS feed (`api/v2/report/course-feed/rss`), checked against `robots.txt` before every request.
- **Public Indian Training Institutes (`crawler/seeds.json`)**: FITA Academy, Besant Technologies, Naresh i Technologies, Ethan's Tech, TryCatch Classes, and C-DAC via `robots.txt`-verified sitemaps and public course pages (`Schema.org/Course` JSON-LD).

### Excluded (Disallowed or Paid)
- **Udemy**: `robots.txt` disallows automated scraping and bot challenges block crawlers; official affiliate/partner API requires registration and credentials.
- **Coursera (`api.coursera.org/api/` & `/search`)**: Disallowed for general bots in `robots.txt`; legacy v1 APIs require Affiliate/Enterprise OAuth tokens. (`crawl.py` checks `robots.txt` first and skips automatically.)
- **edX Discovery API (`discovery.edx.org`)**: Requires registered Enterprise OAuth2 credentials (`Client ID` / `Client Secret`).
- **Google Maps / Places / Directories (Justdial, Sulekha)**: Prohibit automated scraping in ToS/`robots.txt` and Google Places API requires Cloud Billing.
