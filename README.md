# 通用组件库

这里存放的是**已经在实战里验证过、不会再出错**的代码零件。
新项目要用同样的功能时，直接把这里的 `.py` 文件复制到项目里引用，
**不要重新写**——重写就会把踩过的坑重新踩一遍。

## 三个最常见的问题

**1. 在哪查看？**
本文件夹就是：`H:\workbuddy 程序仓库\通用组件库`
直接双击 `README.md` 看这份说明；双击某个 `.py` 文件可用记事本看代码。

**2. 怎么调用里面的功能？**
两种用法，按需选：
- **你只想用程序、不想碰代码**：不用管"调用"。直接在对话里说
  "新项目要用通用组件库的文件选择零件"，我会自动把零件复制过去并接好。
- **要在代码里用**：把零件 `.py` 复制到你的项目目录，然后按下面"怎么用"的例子写两行调用。
  每个零件的调用方法都写在下面了。

**3. 某项功能要调整/修 bug，怎么办？（重要）**
记住一条铁律：**只改组件库这一份，不要改项目里的副本。**
改完后做两步：
1. 双击 `同步到项目.bat` —— 把最新零件刷新到所有登记的项目。
2. 到 cad2su 目录双击 `一键自检.bat` —— 确认各处一致、没有改坏保护。
项目里直接改副本是"改了没生效"的头号原因：下次同步会被覆盖，不同项目还会各改各的。

## 换电脑后怎么用（重要）

组件库已经放在 GitHub 上：`https://github.com/cocolalacoco/workbuddy-common-components`
换到一台新电脑，按下面 4 步走，约 2 分钟：

**第 1 步：把组件库弄到新电脑**

两种办法任选其一：
- **简单**：打开上面的网址 → 点绿色 `Code` → `Download ZIP` → 解压到一个固定位置
  （建议仍叫 `通用组件库`，比如 `D:\workbuddy 程序仓库\通用组件库`）。
- **会-git 的话**：在 Git Bash 里运行
  `git clone https://github.com/cocolalacoco/workbuddy-common-components.git 通用组件库`

**第 2 步：改同步脚本里的项目路径（必做）**

双击 `同步到项目.py` 用记事本打开，找到第 27 行左右的 `PROJECTS`：

```python
PROJECTS = [
    r"H:\workbuddy 工作空间\1  cad2su",   # 这行是旧电脑的路径，改成新电脑的
]
```

把引号里的路径改成新电脑上 cad2su 项目的真实位置（就是有 `app`、`desktop_app.py`
的那个文件夹）。改完保存。有几个项目要用这些零件，就照着加几行。

> 这是唯一需要你手动改的地方。零件代码本身不用动。

**第 3 步：先自检，确认零件没坏**

在新电脑的组件库目录里，命令行运行：

```
python path_memory.py
```

看到"path_memory 自检通过"就说明零件是好的。

**第 4 步：同步到项目**

双击 `同步到项目.bat`，把零件刷新到 `PROJECTS` 里登记的项目。
然后到 cad2su 目录双击 `一键自检.bat`，确认显示"全绿"。

以后这台电脑上改零件，还是照旧：**只改组件库这份 → 同步到项目.bat → 一键自检.bat**。
换电脑不会丢：零件在 GitHub 上，改完记得 `git add` + `git commit` + `git push` 存回去。

## 现在有哪些零件

| 零件文件 | 解决什么问题 | 来自哪个项目 |
|---|---|---|
| `win32_dialogs.py` | 弹 Windows 原生"选文件 / 选文件夹"框，选完必定关闭、不残留、不串路径 | cad2su（踩了双弹框、路径串台、64 位指针等多个坑后稳定） |
| `path_memory.py` | 记住任意多个文件的上次路径，每个文件独立通道、跨软件隔离、跨重启有效 | cad2su（v2 按用户新要求扩展：任意数量、双隔离） |
| `slope/`（目录零件） | 从含「坡」+「标高」图层的 DXF 算坡度几何。可独立出 `.skp`+分段图，也可把三角面融进主模型共用一个 `.skp`。分段/三角化规则已固化，建模引擎优先 SU2024 | cad2su 坡度建模 skill（核心算法原样，仅 SU 调用层适配 2024） |
| `stair.py` | 从含「楼梯」图层的 DXF 生成阶梯四边形面（踏面+踢面），每个闭合矩形=一个梯段，只建楼梯图层、标高定两端与走向，四边形面融进主模型共用一个 `.skp`。步数=floor(平面距离/300mm)、每步固定150mm、余量并末级、几何只在梯段矩形内 | cad2su 楼梯建模（用户 2026-12-22 定规则） |

## 怎么用（给不写代码的人看）

### 零件 1：原生文件对话框 `win32_dialogs.py`

把文件复制到新项目，然后：

```python
import win32_dialogs

path = win32_dialogs.open_file(initial_dir=r"H:\图纸", title="请选择 CAD 图纸")
# path 就是用户选中的完整路径；用户取消则 path == ""

folder = win32_dialogs.pick_folder(initial_dir=r"H:\", title="选择输出目录")

saved = win32_dialogs.save_file(initial_dir=r"H:\", default_name="结果.skp")
```

三个函数：
- `open_file()` —— 选一个已有文件
- `pick_folder()` —— 选一个文件夹
- `save_file()` —— 选保存位置

**为什么必须用这个、不能用网页自带的选文件框？**
因为网页框在桌面程序里选完会残留一个关不掉的窗口，而且会缓存第一次的目录导致
"选完模型再选 CAD 跳到模型目录"。这个零件用 Windows 系统原生框，两个问题都没有。

### 零件 2：路径记忆 `path_memory.py`（v2：任意数量 + 双隔离）

先记住三个概念，一看就懂：

| 概念 | 是什么 | 类比 |
|---|---|---|
| `app` | 软件名 | 一栋楼 |
| `key` | 一个文件的路径槽位 | 楼里的一个独立抽屉 |
| `PathMemory` | 某软件的抽屉柜 | 这栋楼的柜子 |

**为什么这么设计**：你的工作里要记的路径不止三个，以后还会更多。所以不再写死三类，
而是"想要几个就要几个"，每个 key 一个独立文件；再用 `app` 名把不同软件分到不同楼，
做到**两道隔离**：同一软件内文件之间不串、不同软件之间也不串。

```python
from path_memory import PathMemory

# 一个软件一个仓库，app 名决定它住哪栋楼（跨软件隔离的关键）
pm = PathMemory(r"H:\我的项目\out", app="cad2su")

pm.remember("cad",   r"H:\图纸\总图.dxf")    # 第 1 个文件（自动记父目录）
pm.remember("model", r"H:\模型\墙.skp")      # 第 2 个文件
pm.remember("贴图",  r"H:\贴图")             # 第 N 个文件，无需预先登记
d = pm.read("cad")                           # 读回来，重启后依然有效

# 想只操作某一个文件的通道，就取 PathSlot，单独传给别的模块也行：
slot = pm.slot("cad")
slot.remember(r"H:\图纸\总图.dxf")
slot.read()
```

**另一款软件即使也用 key=`cad`，也不会互相覆盖**：

```python
pm2 = PathMemory(r"H:\我的项目\out", app="cad2sculta")
pm2.remember("cad", r"H:\别的图纸.dxf")   # 落在另一栋楼，pm 的 cad 不受影响
```

六条已固化、不要删的规则：
1. 每个 key 一个独立文件，互不覆盖（早期 bug：选完模型再选 CAD 路径串台）。
2. `app` 名分目录，跨软件不串（就是这次新增的核心）。
3. key / app 名做字符清洗，`..\` 之类写不出去，杜绝路径穿越串台。
4. 选"文件夹"记自身，选"文件"记父目录（早期 bug：输出目录退化成 `H:\`）。
5. 过滤程序内部临时目录 `out\_jobs`（早期 bug：文件框钻进任务目录，像残留旧框）。
6. 路径失效就返回空串，让调用方回退默认目录。

**兼容老代码**：不传 `app` 时（`PathMemory(base_dir)`）行为与旧版完全一致，
文件位置也不变；旧版固定的 `cad` / `model` / `outdir` 三类继续可用。

### 零件 3：坡度建模 `slope/`（目录零件）

这是一个**目录**，整目录一起同步（同步脚本的 `DIR_PARTS` 已登记）。给新项目用时，
把整个 `slope/` 复制到项目里，然后：

```python
import sys
sys.path.insert(0, r"H:\新项目")           # slope 目录的父目录
from slope.slope_api import run_slope

r = run_slope(
    dxf_path=r"H:\图纸\坡度图.dxf",
    out_dir=r"H:\输出",
    min_seg=10, step_mm=100,       # 最少分段 / 长边切分步长(mm)
    smooth=True, raw_anchor=True,
    progress=print,                # 进度回调，可传 None
)
if r["ok"]:
    print(r["skp"], r["png"])      # 模型 + 分段图路径
```

**想把坡度融进主模型（推荐，不单独出文件）**：用纯几何入口，只算三角面、不启动 SU、
不落盘，再把三角面转成主模型的 mesh element 注入 `model["elements"]`，和墙体/图块
共用同一个 model.json、同一次渲染、生成同一个 `.skp`：

```python
from slope.slope_api import compute_slope_geometry
g = compute_slope_geometry(dxf_path, min_seg=10, step_mm=100, progress=print)
# g["surfaces"]: [{name, triangles:[[[x,y,z],...],...]}, ...]，坐标是米（DXF/1000）
# 注入主模型时按主模型 meta 对齐坐标系：
#   xy: 坡度值 ×1000 ×scale_applied ×(1/out_scale) - origin
#   z : 坡度值(标高文字，米) ×(1/out_scale)   （origin 只平移 xy）
#
# 单位约定（用户定，不要改成程序猜）：
#   · 平面单位 = 程序开始时界面明确选择，默认毫米(mm)；scale_applied 就是这个确定值，
#     不要读 INSUNITS、也不要按图幅大小猜。
#   · 标高 = 标高文字数值（如 5.00 / 5 / 3 / 1.5）恒按「米」，与平面单位无关。
#     所以 z 只乘 (1/out_scale)，绝不乘平面单位 scale_applied 或 ×1000。
```

目录里 5 个 `.py` 的分工：`slope_api.py`（统一入口：独立 `run_slope` + 纯几何 `compute_slope_geometry`）、
`build_model_v13.py`（建模+SU 调用）、`v13_core.py`（分段核心）、`all_faces_v10.py`（分大段骨架）、
`slope2su.py`（解析/三角化工具库）。`seed_empty.skp` 是 SU2024 触发脚本用的种子模型。

**已固化的规矩，别改**：
1. 分段/三角化规则全在 `v13_core.py` / `all_faces_v10.py` / `slope2su.py`，与 skill 原版逐字节一致，不要动。
2. 唯一相对 skill 的改动是 `build_model_v13.py` 的 **SU 调用层**：优先 SketchUp 2024，
   且 2024 启动时必须带种子 `.skp`（否则脚本不执行）。这是踩坑验证过的。
3. 坡度标示面「上/下」方向来自坡度文字，不要改成按箭头尖端判断。
4. 每类路径独立：坡度 DXF 用独立 key `slope`，不与常规 `cad` 串台。

自检：`python slope/slope_api.py` 会打印找到的 SU 版本，应显示「优先版本 = 2024」。

### 零件 4：楼梯建模 `stair.py`

从含「楼梯」图层的 DXF 生成阶梯四边形面，融进主模型。只算几何、不启动 SU、不落盘：

```python
from stair import compute_stair_geometry
r = compute_stair_geometry(r"H:\图纸\楼梯.dxf")
# r["surfaces"]: [{name, quads:[[[x,y,z],...],...], note, z0, z1, segment}, ...]
# 每级一个 surface（踏面+踢面各一个四边形），quads 是米为单位的绝对坐标，
# 每个面 4 点、无对角线。与坡度零件同量纲，可直接注入主模型 model["elements"] 共用一个 .skp。
# r["segments"]: 每段摘要 [{index, steps, plan_m, tread_last_mm, z_low, z_high,
#                          z_top, elev_gap_m, axis}]，elev_gap_m 是实际总高与标注高差的偏差。
```

**已固化的建模规则（用户定，别改）**：
1. 有「楼梯」图层才启动；只建楼梯图层内容，标高图层只读标高不出几何。
2. 楼梯图层里每个闭合矩形 = 一个独立梯段，各自建模（支持一张图多段楼梯）。
3. 走向沿边线 = 矩形长边（与坡度建模的段头/段尾/边线同构）；标高文字只判哪端是段头（低）、哪端是段尾（高），不参与定走向轴。
4. **步数 = 平面距离 ÷ 300mm 取整（floor）**，忽略按高差算出的级数；几何只在梯段矩形内生成，绝不超出楼梯范围。
5. 每步**固定 150mm 高**；平面余量全部并到最后一级踏面。
6. 单位（同坡度，别改）：平面单位由界面选、默认 mm；标高文字恒按米；z 只取标高米值，不乘平面单位。
7. 后果（用户已知悉接受）：固定 150mm + 平面定步数，终点标高与标注可能不符，`r["segments"][i]["elev_gap_m"]` 如实给出偏差，便于反推。
8. **单标高梯段**（用户 2026-12-22 定）：若某梯段只关联到 1 个标高文字（另一端标高超出关联范围），仍生成——以该标高最靠近的矩形边为低端、按边方向定走向轴，从低端往高端铺；超出范围的高端标高忽略，摘要里 `z_high`/`elev_gap_m` 记为 `None`（未知）。步数/步高仍按规则 4/5。

自检：`python stair.py` 用内置合成图纸验证，应打印「stair 自检通过（2 段 / 21 级 / 42 四边形面…）」与「stair 单标高自检通过（1 段 / 6 级…）」。

> 注意：天正/浩辰生成的楼梯若是 `ACAD_PROXY_ENTITY` 代理实体，ezdxf 读不出踏步线。
> 本零件按「矩形外框 + 两端标高」建模，代理实体不影响——只要楼梯图层有围成梯段的线、标高图层有两端标高即可。

## 怎么验证零件还正常

每个零件都能单独自检。命令行运行：

```
python win32_dialogs.py     # 会弹一个测试对话框
python path_memory.py       # 打印"path_memory 自检通过"
```

> 说明：`win32_dialogs.py` 目前没有内置自检入口时，跳过第一条即可；
> 关键是在真实项目里点一次"选择文件"，确认不残留、不串路径。

## 往库里加新零件（重要规矩）

当一个功能**第二次**被写、或者某个 bug **第二次**被修时，就该把它抽成零件放进来。
每个零件必须配三样东西，缺一不可：

1. **零件代码** —— 一个 `.py` 文件，尽量不依赖特定项目。
2. **上面这张表加一行** —— 它解决什么问题、来自哪个项目。
3. **一段自检方法** —— 能单独跑一下确认没坏。

以后遇到同类需求，先来这里翻一翻，有就直接用，没有再新建。
