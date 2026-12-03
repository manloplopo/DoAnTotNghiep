import os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from products.recommendation.rmse_alt import run_rmse_alt
out = run_rmse_alt()
print("nguon:", out["source"], "| tong:", out["n_total"], "| train:", out["n_train"], "| test:", out["n_test"])
for r in out["results"]:
    print("%-50s %.4f" % (r["model"], r["rmse"]))
print("XONG")
