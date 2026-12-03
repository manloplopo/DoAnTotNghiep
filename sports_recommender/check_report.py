import os, platform, pprint
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.conf import settings
from django.contrib.auth.models import User
from products.models import Product, UserInteraction, StockMovement
from products.recommendation.evaluate import run_full_evaluation, _load_rating_frame

print("=== MOI TRUONG ===")
print("Python", platform.python_version(), "| Django", django.get_version())
db = settings.DATABASES["default"]
print("DB engine:", db["ENGINE"], "|", db["NAME"], "|", db.get("HOST"))
for pkg in ("sklearn", "pandas", "numpy", "surprise", "sentence_transformers", "segno", "openpyxl"):
    try:
        m = __import__(pkg); print(pkg, getattr(m, "__version__", "co cai"))
    except Exception:
        print(pkg, "KHONG CAI")

print("\n=== DU LIEU ===")
n_users = UserInteraction.objects.values("user").distinct().count()
n_prod = Product.objects.count()
n_inter = UserInteraction.objects.count()
pairs = UserInteraction.objects.values("user", "product").distinct().count()
print("tong user:", User.objects.count(), "| user co tuong tac:", n_users)
print("so san pham:", n_prod, "| so luot tuong tac:", n_inter)
print("so cap (user,product) duy nhat:", pairs)
if n_users and n_prod:
    print("do thua theo cap duy nhat:", round(1 - pairs / (n_users * n_prod), 4))
    print("do thua theo luot:", round(1 - n_inter / (n_users * n_prod), 4))
print("so danh gia sao:", UserInteraction.objects.filter(action="rating").count())
print("StockMovement:", StockMovement.objects.count())

print("\n=== DANH GIA TOP-K (K=3) ===")
recalls = {}
for seed in (42, 7, 123):
    res = run_full_evaluation(top_k=3, seed=seed)
    if not res:
        print("seed", seed, ": khong du du lieu"); continue
    print("\n-- seed", seed)
    for r in res["sweep"]:
        print("w=%.1f users=%d hits=%d P=%.4f R=%.4f F1=%.4f" % (
            r["w"], r["users_evaluated"], r["hits"], r["precision"], r["recall"], r["f1"]))
        recalls.setdefault(r["w"], []).append(r["recall"])
    for k in ("popular", "random"):
        r = res[k]
        print("%s hits=%.2f P=%.4f R=%.4f F1=%.4f" % (k, r["hits"], r["precision"], r["recall"], r["f1"]))
print("\nRecall TB 3 seed:", {w: round(sum(v) / len(v), 4) for w, v in recalls.items()})

print("\n=== RMSE ===")
frame, used = _load_rating_frame("auto")
print("nguon auto =", used, "| so mau =", len(frame))
from products.recommendation.rmse_alt import run_rmse_alt
pprint.pprint(run_rmse_alt())
try:
    from products.recommendation.evaluate import run_rmse
    pprint.pprint(run_rmse())
except Exception as e:
    print("run_rmse (Surprise) loi:", repr(e))
print("\n=== XONG ===")
