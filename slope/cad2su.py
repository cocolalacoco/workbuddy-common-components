# -*- coding: utf-8 -*-
"""cad2su 坡度建模 · 通用命令行入口（无网页端）。

从含“坡”图层的 DXF 生成坡度分段图与 SketchUp 模型。规则：
- 分大段按标高线（同标高段不跳过）；坡度标示（百分比文字）面不分段，按坡度建面；
- 大段内分小段：长边每 step_mm 切分，最少 min_seg 段，短边同段数均分，连同标高点；
- 成面按大段分组三角化（段间不跨连），内部网格边线柔化消隐（可关）。

示例：
  python cad2su.py --dxf D:/proj/input.dxf --task all
  python cad2su.py --dxf D:/proj/input.dxf --task draw --out D:/proj/out
  python cad2su.py --dxf D:/proj/input.dxf --task model --min-seg 10 --step-mm 100 --open-su
"""
import os, sys, argparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def draw_segments(dxf_path, out_dir, min_seg=10, step_mm=100.0, use_raw_anchor=True):
    """生成全部面分段图（大段标高线 + 段内等高线），返回 PNG 路径。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from v13_core import compute

    d = compute(min_seg=min_seg, step_mm=step_mm, dxf_path=dxf_path,
                use_raw_anchor=use_raw_anchor)
    RINGS, CONTS, GRADE_FACES = d["RINGS"], d["CONTS"], d["GRADE_FACES"]
    fig, axes = plt.subplots(4, 4, figsize=(22, 20))
    cmap = plt.cm.viridis
    for fi in range(len(RINGS)):
        ax = axes.flat[fi]
        ring, anchors = RINGS[fi]
        ax.fill([q[0] for q in ring], [q[1] for q in ring], color="#eef3f7", zorder=0)
        ax.plot([q[0] for q in ring] + [ring[0][0]], [q[1] for q in ring] + [ring[0][1]],
                color="#111", lw=1.2, zorder=4)
        zs = [a["z"] for a in anchors]
        zmin, zmax = (min(zs), max(zs)) if zs else (0, 1)
        if zmax - zmin < 1e-9:
            zmax = zmin + 1
        for pa, pb, z in CONTS.get(fi, []):
            ax.plot([pa[0], pb[0]], [pa[1], pb[1]],
                    color=cmap((z - zmin) / (zmax - zmin)), lw=0.45, zorder=5)
        for an in anchors:
            ax.plot([an["p"][0][0], an["p"][1][0]], [an["p"][0][1], an["p"][1][1]],
                    color="#d62728", lw=2.2, zorder=6)
        xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
        ax.set_xlim(min(xs) - 3, max(xs) + 3); ax.set_ylim(min(ys) - 3, max(ys) + 3)
        ax.set_aspect("equal"); ax.grid(alpha=0.12)
        if fi in GRADE_FACES:
            ax.set_title("面%02d 坡度%s 不分段" % (fi + 1, GRADE_FACES[fi]["text"]))
        else:
            ax.set_title("面%02d 等高线%d" % (fi + 1, len(CONTS.get(fi, []))))
    for j in range(len(RINGS), 16):
        axes.flat[j].axis("off")
    fig.tight_layout()
    os.makedirs(out_dir, exist_ok=True)
    png = os.path.join(out_dir, "所有面_分段图.png")
    fig.savefig(png, dpi=150)
    plt.close(fig)
    return png


def main():
    ap = argparse.ArgumentParser(description="cad2su 坡度建模：从 DXF 生成分段图与 SU 模型")
    ap.add_argument("--dxf", required=True, help="输入 DXF 文件路径")
    ap.add_argument("--out", default=None, help="输出目录（默认 <DXF目录>/cad2su_out）")
    ap.add_argument("--task", choices=["draw", "model", "all"], default="all",
                    help="draw=分段图, model=模型, all=两者（默认 all）")
    ap.add_argument("--min-seg", type=int, default=10, help="最少分段数（默认10）")
    ap.add_argument("--step-mm", type=float, default=100.0, help="长边切分步长 mm（默认100）")
    ap.add_argument("--open-su", action="store_true", help="生成模型后用 SketchUp 打开")
    ap.add_argument("--no-smooth", action="store_true", help="不柔化内部网格边线（默认柔化消隐）")
    ap.add_argument("--no-raw-anchor", action="store_true", help="标高线端点一律延长到边界")
    a = ap.parse_args()

    dxf = os.path.abspath(a.dxf)
    if not os.path.exists(dxf):
        print("错误：DXF 不存在：", dxf); sys.exit(2)
    out = os.path.abspath(a.out) if a.out else os.path.join(os.path.dirname(dxf), "cad2su_out")
    os.makedirs(out, exist_ok=True)
    print("输入 DXF:", dxf)
    print("输出目录:", out)
    print("参数: 最少 %d 段, 步长 %g mm, 任务 %s" % (a.min_seg, a.step_mm, a.task))

    if a.task in ("draw", "all"):
        print("→ 生成分段图...")
        png = draw_segments(dxf, out, a.min_seg, a.step_mm,
                            use_raw_anchor=not a.no_raw_anchor)
        print("  分段图:", png)

    if a.task in ("model", "all"):
        print("→ 生成模型（SketchUp 可能需 1~3 分钟）...")
        from build_model_v13 import build
        skp, n, t = build(min_seg=a.min_seg, step_mm=a.step_mm, dxf_path=dxf,
                          out_dir=out, open_su=a.open_su,
                          smooth_edges=not a.no_smooth,
                          use_raw_anchor=not a.no_raw_anchor)
        print("  模型:", skp)
        print("  完成: %d 曲面 / %d 三角面" % (n, t))
    print("=== 全部完成 ===")


if __name__ == "__main__":
    main()
