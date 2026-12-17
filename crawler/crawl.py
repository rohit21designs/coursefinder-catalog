name: Crawl Public Course Catalog

on:
  schedule:
    - cron: '0 3 * * *'   # Daily refresh at 03:00 UTC
  workflow_dispatch:

permissions:
  contents: write

jobs:
  crawl-and-publish:
    runs-on: ubuntu-latest

    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.12'

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          if [ -f requirements.txt ]; then
            pip install -r requirements.txt
          elif [ -f crawler/requirements.txt ]; then
            pip install -r crawler/requirements.txt
          else
            echo "No requirements.txt found. Installing common crawler packages."
            pip install requests beautifulsoup4 lxml
          fi

      - name: Run polite public course crawler
        run: python3 crawler/crawl.py

      - name: Validate docs/courses.json and docs/crawl_report.json
        run: |
          python3 <<'PY'
          import json, os

          courses_file = 'docs/courses.json'
          report_file = 'docs/crawl_report.json'

          for path in [courses_file, report_file]:
              if not os.path.exists(path):
                  raise FileNotFoundError(f'Missing required file: {path}')

          with open(courses_file, encoding='utf-8') as f:
              data = json.load(f)

          courses = data.get('courses', [])
          assert isinstance(courses, list), 'Courses must be a list'
          assert len(courses) > 0, 'Catalog must contain at least one course'

          for i, c in enumerate(courses):
              src = c.get('sourceUrl') or ''
              assert src.startswith(('https://', 'http://')), f'Invalid sourceUrl at course {i}: {src}'
              assert c.get('verifiedRating') is None, f'Unverified rating at course {i}'

          with open(report_file, encoding='utf-8') as f:
              report = json.load(f)

          assert report.get('totalCourses') == len(courses), 'Course count mismatch'

          print('COURSE CATALOG VALIDATION SUCCESSFUL')
          print(f'Total courses: {len(courses)}')
          PY

      - name: Commit updated course catalog
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add docs/courses.json docs/crawl_report.json
          if git diff --staged --quiet; then
            echo "No catalog changes detected."
          else
            git commit -m "chore: update public courses catalog"
            git push
          fi
