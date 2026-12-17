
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
      # 1. Checkout repository
      - name: Checkout repository
        uses: actions/checkout@v4

      # 2. Set up Python
      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.12'

      # 3. Install dependencies (if requirements.txt exists)
      - name: Install dependencies
        run: |
          if [ -f requirements.txt ]; then
            python -m pip install --upgrade pip
            pip install -r requirements.txt
          else
            echo "No requirements.txt found. Skipping dependency installation."
          fi

      # 4. Run public course crawler
      - name: Run polite public course crawler
        run: python3 crawler/crawl.py

      # 5. Validate generated JSON files
      - name: Validate docs/courses.json and docs/crawl_report.json
        run: |
          python3 <<'PY'
          import json
          import os
          import sys

          courses_file = 'docs/courses.json'
          report_file = 'docs/crawl_report.json'

          # Check required files
          for path in [courses_file, report_file]:
              if not os.path.exists(path):
                  raise FileNotFoundError(f'Missing required file: {path}')

          # Load courses
          with open(courses_file, encoding='utf-8') as f:
              data = json.load(f)

          courses = data.get('courses', [])

          assert isinstance(courses, list), 'Courses must be a list'
          assert len(courses) > 0, 'Catalog must contain at least one course'

          # Validate individual courses
          for index, course in enumerate(courses):
              src = course.get('sourceUrl') or ''

              assert src.startswith(('https://', 'http://')), (
                  f'Invalid sourceUrl at course {index}: {src}'
              )

              assert course.get('verifiedRating') is None, (
                  f'Fabricated or unverified rating at course {index}'
              )

          # Load crawl report
          with open(report_file, encoding='utf-8') as f:
              report = json.load(f)

          assert report.get('totalCourses') == len(courses), (
              'Course count mismatch between courses.json and crawl_report.json'
          )

          print('====================================')
          print('COURSE CATALOG VALIDATION SUCCESSFUL')
          print(f'Total courses: {len(courses)}')
          print('Source URLs: Validated')
          print('Verified ratings: No fabricated ratings')
          print('Crawl report: Validated')
          print('====================================')
          PY

      # 6. Commit and push updated catalog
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
