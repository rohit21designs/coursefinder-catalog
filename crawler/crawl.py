name: Crawl Public Course Catalog

on:
  schedule:
    - cron: '0 3 * * *' # Daily refresh at 03:00 UTC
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

      - name: Run polite public course crawler
        run: python3 crawler/crawl.py

      - name: Validate docs/courses.json & docs/crawl_report.json schema
        run: |
          python3 -c "
          import json
          data = json.load(open('docs/courses.json', encoding='utf-8'))
          courses = data.get('courses', [])
          assert len(courses) > 0, 'Catalog must contain at least one course'
          for c in courses:
              src = c.get('sourceUrl') or ''
              assert src.startswith(('https://', 'http://')), f'Missing sourceUrl: {c}'
              assert c.get('verifiedRating') is None, 'Never fabricate ratings'
          report = json.load(open('docs/crawl_report.json', encoding='utf-8'))
          assert report.get('totalCourses') == len(courses)
          print(f'Validated {len(courses)} courses and crawl_report.json')
          "

      - name: Commit updated docs/courses.json and docs/crawl_report.json
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add docs/courses.json docs/crawl_report.json
          git diff --staged --quiet || git commit -m "chore: update public courses catalog"
          git push
