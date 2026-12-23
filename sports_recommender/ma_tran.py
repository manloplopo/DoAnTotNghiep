import matplotlib.pyplot as plt

plt.imshow([[1, 0], [0, 0]], cmap="Greens", vmin=0, vmax=2)
cells = [["TP = 21", "FP = 237"], ["FN = 65", "TN (không tính)"]]
for i in range(2):
    for j in range(2):
        plt.text(j, i, cells[i][j], ha="center", va="center", fontsize=14)
plt.xticks([0, 1], ["Món bị giấu", "Món khác"])
plt.yticks([0, 1], ["Được gợi ý", "Không gợi ý"])
plt.title("Hybrid w = 0,7 (top 3, trung bình 3 lần chia)")
plt.tight_layout()
plt.savefig("ma_tran.png", dpi=200)
plt.show()