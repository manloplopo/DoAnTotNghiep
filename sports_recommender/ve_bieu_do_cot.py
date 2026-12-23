import matplotlib.pyplot as plt

# Recall@3 (%) lấy từ kết quả đánh giá trong báo cáo, trung bình 3 lần chia
names = ["Ngẫu nhiên", "Phổ biến", "Nội dung", "Cộng đồng", "Kết hợp\n(w=0,7)"]
values = [2.3, 9.7, 15.9, 15.9, 24.4]
colors = ["#9CA3AF", "#9CA3AF", "#88C070", "#88C070", "#F28C28"]

plt.figure(figsize=(10, 5.5))
bars = plt.bar(names, values, color=colors)
labels = [f"{v:.1f}%".replace(".", ",") for v in values]
plt.bar_label(bars, labels=labels, fontsize=16, fontweight="bold", padding=3)
plt.title("Tỉ lệ đoán trúng trong 3 món gợi ý (càng cao càng tốt)", fontsize=15, pad=15)
plt.xticks(fontsize=13)
plt.yticks([])
for side in ("top", "right", "left"):
    plt.gca().spines[side].set_visible(False)
plt.margins(y=0.15)
plt.tight_layout()
plt.savefig("bieu_do_cot.png", dpi=200)
plt.show()