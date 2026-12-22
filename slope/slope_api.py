# -*- coding: utf-8 -*-
"""坡度建模零件 · 统一 Python API（供桌面程序服务端调用）。

把 skill 原本的命令行入口封装成函数，避免服务端去拼 CLI 参数、
解析 stdout。分段/三角化算法全部复用同目录的 v13_core.py /
build_model_v13.py / slope2su.py，本文件只做：
  1. 参数校验与路径规范化
  2. 分段图 + 模型两步调用
  3. 结构化返回 {ok, skp, png, surfaces, triangles, msg}

用法：
    from slope.slope_api import run_slope
    r = run_slope(dxf_path, out_dir, min_seg=10, step_mm=100,
                  smooth=True, raw_anchor=True, progress=print)
    if r["ok"]:
        print(r["skp"], r["png"])
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _no_log(msg):
    pass


def run_slope(dxf_path, out_dir, min_seg=10, step_mm=100.0,
              smooth=True, raw_anchor=True, progress=None, task="all"):
    """跑一次坡度建模。

    dxf_path : 输入 DXF（含“坡”图层 + 标高图层）
    out_dir  : 输出目录（自动创建）
    min_seg  : 最少分段数（默认 10）
    step_mm  : 长边切分步长 mm（默认 100）
    smooth   : 是否柔化内部网格边线（默认 True）
    raw_anchor: 端点落在边界用 CAD 原始端点（默认 True）
    progress : 回调 progress(msg)，可为 None
    task     : all | draw | model（默认 all）
    返回 dict：ok / skp / png / surfaces / triangles / msg / error
    """
    say = progress or _no_log
    result = {"ok": False, "skp": "", "png": "", "surfaces": 0,
              "triangles": 0, "msg": "", "error": ""}
    try:
        dxf = os.path.abspath(dxf_path)
        if not os.path.isfile(dxf):
            result["error"] = "DXF 不存在：" + dxf
            return result
        out = os.path.abspath(out_dir)
        os.makedirs(out, exist_ok=True)
        result["_dxf"] = dxf
        result["_out"] = out

        if task in ("draw", "all"):
            say("生成坡度分段图…")
            from cad2su import draw_segments
            png = draw_segments(dxf, out, min_seg, step_mm,
                                use_raw_anchor=raw_anchor)
            result["png"] = png
            say("分段图：" + png)

        if task in ("model", "all"):
            say("生成坡度模型（SketchUp 可能需 1~3 分钟）…")
            from build_model_v13 import build
            skp, n, t = build(min_seg=min_seg, step_mm=step_mm, dxf_path=dxf,
                              out_dir=out, open_su=False, progress=say,
                              smooth_edges=smooth, use_raw_anchor=raw_anchor)
            result["skp"] = skp
            result["surfaces"] = n
            result["triangles"] = t
            say("模型：%s（%d 曲面 / %d 三角面）" % (skp, n, t))

        result["ok"] = True
        result["msg"] = "坡度建模完成"
        return result
    except Exception as e:
        result["error"] = "%s: %s" % (type(e).__name__, e)
        say("坡度建模失败：" + result["error"])
        return result


def compute_slope_geometry(dxf_path, min_seg=10, step_mm=100.0,
                           raw_anchor=True, progress=None):
    """只算坡度三角面几何，不启动 SketchUp、不生成任何独立文件。

    供桌面程序把坡度作为「建模模块」融进主模型：返回的 triangles 是米为单位的
    绝对坐标 [[x,y,z],...]，与 src/parser.py 的主模型坐标（out_unit=m）同一量纲。
    分段/三角化算法全部复用同目录 build_model_v13 / v13_core，本函数只做几何组装，
    不碰 make_skp_light（那是独立出 .skp 的旧路径）。

    返回 dict：ok / surfaces / triangles / error
      surfaces: [{name, triangles:[[[x,y,z],...], ...], note}, ...]
    """
    say = progress or _no_log
    result = {"ok": False, "surfaces": [], "triangles": 0, "error": ""}
    try:
        dxf = os.path.abspath(dxf_path)
        if not os.path.isfile(dxf):
            result["error"] = "DXF 不存在：" + dxf
            return result
        from build_model_v13 import compute, seg_triangles, grade_surface
        d = compute(min_seg=min_seg, step_mm=step_mm, dxf_path=dxf,
                    use_raw_anchor=raw_anchor)
        RINGS, SEG_DATA, GRADE_FACES = d["RINGS"], d["SEG_DATA"], d["GRADE_FACES"]
        import ezdxf
        from shapely.geometry import Point, Polygon
        doc = ezdxf.readfile(d["PARAMS"]["dxf"])
        # 坡度标示文字：定位它落在哪个面内（与 build_model_v13.build 完全一致）
        grade_texts = {}
        for e in doc.modelspace():
            if e.dxftype() == "TEXT" and "%%P" in e.dxf.text:
                px, py = e.dxf.insert.x / 1000.0, e.dxf.insert.y / 1000.0
                for fi in GRADE_FACES:
                    if Polygon(RINGS[fi][0]).buffer(0).contains(Point(px, py)):
                        grade_texts[fi] = (px, py)
        surfaces = []
        for fi in range(len(RINGS)):
            ring, anchors = RINGS[fi]
            if fi in GRADE_FACES:
                tris = grade_surface(fi, ring, GRADE_FACES[fi], grade_texts)
                note = "坡度标示%s 不分段" % GRADE_FACES[fi]["text"]
            else:
                segs = SEG_DATA.get(fi, [])
                tris = []
                for seg in segs:
                    tris.extend(seg_triangles(seg))
                note = "大段%d" % len(segs)
            if not tris:
                continue
            allz = [p[2] for t in tris for p in t]
            surfaces.append({
                "name": "坡面%02d" % (fi + 1),
                "triangles": tris,
                "note": note,
                "z0": round(min(allz), 3), "z1": round(max(allz), 3),
            })
            say("面%02d %s 三角%d z=%.1f~%.1f"
                % (fi + 1, note, len(tris), min(allz), max(allz)))
        result["ok"] = True
        result["surfaces"] = surfaces
        result["triangles"] = sum(len(s["triangles"]) for s in surfaces)
        say("有效曲面 %d 个，三角面 %d 个" % (len(surfaces), result["triangles"]))
        return result
    except Exception as e:
        result["error"] = "%s: %s" % (type(e).__name__, e)
        say("坡度几何计算失败：" + result["error"])
        return result


def open_skp_in_2024(skp_path):
    """用 SketchUp 2024 打开模型（不阻塞）。"""
    try:
        from build_model_v13 import find_sketchup_prefer_2024
        exe, _y = find_sketchup_prefer_2024()
        if not exe:
            return False
        import subprocess
        subprocess.Popen([exe, skp_path])
        return True
    except Exception:
        return False


if __name__ == "__main__":
    # 命令行自检：打印找到的 SU 版本，确认 2024 适配生效
    from build_model_v13 import find_sketchup_prefer_2024
    exe, year = find_sketchup_prefer_2024()
    print("SU 调用层自检：优先版本 =", year, "路径 =", exe)
    print("种子文件存在 =", os.path.isfile(SEED_SKP) if 'SEED_SKP' in globals()
          else os.path.isfile(os.path.join(HERE, "seed_empty.skp")))
