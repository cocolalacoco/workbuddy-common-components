# -*- coding: utf-8 -*-
"""把组件库里的零件同步到各个项目（一键，双击 bat 即可）。

为什么要同步而不是让项目直接引用组件库？
  项目要能单独复制/打包给别人用，不能依赖一个外部文件夹。
  所以项目里放一份副本，组件库是"唯一真相来源"，改完组件库后跑本脚本
  把最新零件刷新到所有项目，保证各处一致。

用法：
  python 同步到项目.py            -> 同步全部零件到所有登记的项目
  python 同步到项目.py --check    -> 只检查是否一致，不改动任何文件

如何登记新项目 / 新零件：改下面的 PROJECTS 和 PARTS 两个清单即可。
"""
import os
import sys
import shutil
import hashlib

# 组件库自己所在目录
LIB = os.path.dirname(os.path.abspath(__file__))

# 需要同步的单文件零件（组件库里的文件名）
PARTS = ["win32_dialogs.py", "path_memory.py", "stair.py"]

# 需要同步的目录零件（组件库里的目录名，整个目录一起复制到项目同名目录）
DIR_PARTS = ["slope"]

# 登记使用这些零件的项目；每个项目里零件放在这个相对路径
PROJECTS = [
    r"H:\workbuddy 工作空间\1  cad2su",
    # 以后新项目照这行加，例如：
    # r"H:\workbuddy 工作空间\2  新项目",
]


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def main():
    check_only = "--check" in sys.argv
    print("=" * 60)
    print("组件库同步" + ("（仅检查）" if check_only else ""))
    print("=" * 60)

    problems = 0
    for proj in PROJECTS:
        if not os.path.isdir(proj):
            print("  [提示] 项目不存在，跳过：%s" % proj)
            continue
        print("\n项目：%s" % proj)
        for part in PARTS:
            src = os.path.join(LIB, part)
            dst = os.path.join(proj, part)
            if not os.path.isfile(src):
                print("  [失败] 组件库缺零件：%s" % part)
                problems += 1
                continue
            # 项目里还没有这个零件：算正常（该项目可能没用到）
            if not os.path.exists(dst):
                print("  [跳过] 项目未使用该零件：%s" % part)
                continue
            same = md5(src) == md5(dst)
            if same:
                print("  [一致] %s" % part)
            elif check_only:
                print("  [不一致] %s —— 项目副本与组件库不同，请运行同步" % part)
                problems += 1
            else:
                shutil.copy2(src, dst)
                print("  [已更新] %s —— 已用组件库版本覆盖" % part)

        # 目录零件：整个目录逐文件同步（含新增/删除的文件）
        for part in DIR_PARTS:
            src_dir = os.path.join(LIB, part)
            dst_dir = os.path.join(proj, part)
            if not os.path.isdir(src_dir):
                print("  [失败] 组件库缺目录零件：%s" % part)
                problems += 1
                continue
            if not os.path.isdir(dst_dir):
                if check_only:
                    print("  [不一致] 目录零件缺失：%s —— 请运行同步" % part)
                    problems += 1
                else:
                    shutil.copytree(src_dir, dst_dir)
                    print("  [已复制] 目录零件 %s" % part)
                continue
            # 逐文件比对；忽略 __pycache__ 等非零件文件
            src_files = {f for f in os.listdir(src_dir)
                         if os.path.isfile(os.path.join(src_dir, f)) and f != "__init__.py"}
            dst_files = {f for f in os.listdir(dst_dir)
                         if os.path.isfile(os.path.join(dst_dir, f))}
            diff = []
            for f in sorted(src_files):
                s, d = os.path.join(src_dir, f), os.path.join(dst_dir, f)
                if not os.path.exists(d) or md5(s) != md5(d):
                    diff.append(f)
            if not diff:
                print("  [一致] 目录零件 %s（%d 个文件）" % (part, len(src_files)))
            elif check_only:
                print("  [不一致] 目录零件 %s 不同：%s" % (part, ", ".join(diff)))
                problems += 1
            else:
                for f in diff:
                    shutil.copy2(os.path.join(src_dir, f), os.path.join(dst_dir, f))
                print("  [已更新] 目录零件 %s（%d 个文件）" % (part, len(diff)))

    print("\n" + "=" * 60)
    if check_only:
        if problems:
            print(">>> 有 %d 处不一致，请运行同步（双击 同步到项目.bat）" % problems)
        else:
            print(">>> 全部一致，无需同步。")
    else:
        print(">>> 同步完成。各项目副本已与组件库一致。")
    print("=" * 60)
    return 1 if (check_only and problems) else 0


if __name__ == "__main__":
    sys.exit(main())
