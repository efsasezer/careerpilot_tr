"""Testler gerçek careerpilot.db dosyasına dokunmaz; geçici bir veritabanı kullanır."""

import os
import tempfile
import time
from pathlib import Path

_TEST_DIR = Path(tempfile.mkdtemp(prefix="careerpilot-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DIR / 'test.db'}"
os.environ["CAREERPILOT_DB_AUTOCREATE"] = "true"
os.environ["CAREERPILOT_DISABLE_SCHEDULER"] = "true"
os.environ["CAREERPILOT_SOURCE_REQUEST_DELAY_SECONDS"] = "0"
os.environ["CAREERPILOT_DISABLE_RESULT_CHECK"] = "true"

# Uygulama her yerde Türkiye saatini kullanır (backend/clock.py); testlerdeki `date.today()` de aynı günü
# göstermeli. Yoksa UTC çalışan CI'da 21:00-24:00 arasında "bugün" bir gün geride kalır ve gün sayan
# testler başarısız olur.
os.environ["TZ"] = "Europe/Istanbul"
if hasattr(time, "tzset"):
    time.tzset()
