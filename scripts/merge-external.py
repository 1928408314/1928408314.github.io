#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把外部源索引合并进本仓库 Packages（多源），并修复失效的上游 raw 链接。

1) 本地 debs/ 命中 -> Filename 用 debs/<文件名>
2) 在线外部源（SOURCES）合并；本地没命中且回落镜像（MIRRORS）里有同
   (Package, Architecture) 的包 -> 整条记录改用镜像（Version/Size/哈希/Filename
   以镜像为准，展示/依赖字段从原记录补齐），上游 debs 被清空造成的 404 就改指作者官方源
3) 继承修复（legacy）：构建机常常拉不到外部索引（海外 IP / 上游 404），一旦拉不到
   索引就会缩水上千条。做法是：
   - 从仓库 HEAD 的上一版 Packages 提取所有「绝对外链」记录（debs/ 本地记录由
     apt-ftparchive 重新生成，不继承）
   - 落盘 scripts/legacy-mowang.txt 固化，下次构建即使完全断网也不掉包
   - 每条按「本地命中 -> 镜像补位 -> 保留原链」处理，失效上游（mowang raw 已被
     整目录清空）自动改指作者官方镜像
"""
import os, sys, re, subprocess, urllib.request, urllib.parse

SOURCES = [
    ("mowang", "https://mowang7426.github.io/mowang/Packages",
     "https://raw.githubusercontent.com/mowang7426/mowang/main/debs/"),
    ("byg", "https://byg.iosios.net/Packages",
     "https://byg.iosios.net/debs/"),
]

# 兜底镜像：上游 raw 404 时按包名精确改指向这里（作者官方源优先）
MIRRORS = [
    ("mjh", "https://apt.mjh.im/Packages", "https://apt.mjh.im/"),
]

# 已被清空/整体 404 的上游文件根（用于统计与镜像优先）
BROKEN_HOSTS = (
    "raw.githubusercontent.com/mowang7426/mowang/",
)

PREV_PACKAGES = os.environ.get("PREV_PACKAGES", "/tmp/Packages.prev")
LEGACY_FILE = "scripts/legacy-mowang.txt"

CACHE_DIR = "/tmp"
KEEP_IF_MISSING = ("name", "description", "depends", "pre-depends", "conflicts",
                   "replaces", "provides", "section", "author", "maintainer",
                   "icon", "depiction", "sileodepiction", "moderndepiction",
                   "homepage", "tag")


def fetch(url):
    fn = os.path.join(CACHE_DIR, "ext_" + urllib.parse.quote(url, safe="")[-60:].replace("/", "_"))
    if os.path.isfile(fn) and os.path.getsize(fn) > 500:
        return open(fn, encoding="utf-8", errors="replace").read()
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read()
    txt = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    open(fn, "w", encoding="utf-8").write(txt)
    return txt


def fields(rec):
    d = {}
    for line in rec.split("\n"):
        if line.startswith(" ") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        d[k.strip().lower()] = v.strip()
    return d


def basename(fn):
    n = (fn or "").strip().split("?")[0]
    return n.rstrip("/").split("/")[-1]


def vkey(v):
    out = []
    for tok in re.split(r"[^0-9A-Za-z]+", v or ""):
        if not tok:
            continue
        out.append((0, int(tok)) if tok.isdigit() else (1, tok))
    return out


def absolute(base, fn):
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", fn or ""):
        return fn
    p = (fn or "").strip()
    if p.startswith("./"):
        p = p[2:]
    elif p.startswith("/"):
        p = p[1:]
    return base + urllib.parse.quote(p, safe="/")


def build_mirror_index():
    """(package, architecture) -> (fields, raw_record)；同键取版本最高"""
    idx = {}
    for name, url, base in MIRRORS:
        try:
            up = fetch(url)
        except Exception as e:
            print("  [mirror:%s] 拉取失败: %s" % (name, e))
            continue
        n = 0
        for rec in up.split("\n\n"):
            rec = rec.strip("\n")
            if not rec.strip():
                continue
            f = fields(rec)
            pkg, arch, fn = f.get("package"), f.get("architecture"), f.get("filename")
            if not (pkg and arch and fn):
                continue
            f["_abs"] = absolute(base, fn)
            f["_mirror"] = name
            key = (pkg.lower(), arch.lower())
            old = idx.get(key)
            if old is None or vkey(f.get("version")) > vkey(old[0].get("version")):
                idx[key] = (f, rec)
            n += 1
        print("  [mirror:%s] 索引 %d 条" % (name, n))
    return idx


def lookup_mirror(idx, pkg, arch):
    if not (pkg and arch):
        return None
    a = arch.lower()
    hit = idx.get((pkg.lower(), a))
    if hit:
        return hit
    # roothide 变体：索引里常见「同包名 + arm64e」，官方源另开了 .roothide 包
    if a.endswith("arm64e"):
        for cand in (pkg + ".roothide", pkg + "-roothide", pkg.replace(".roothide", "")):
            hit = idx.get((cand.lower(), a))
            if hit:
                return hit
    # arm64 / arm 同类互认
    if a in ("iphoneos-arm64", "iphoneos-arm"):
        for alt in ("iphoneos-arm64", "iphoneos-arm"):
            hit = idx.get((pkg.lower(), alt))
            if hit:
                return hit
    return None


def mirror_record(mf, mrec, orig_rec):
    """镜像记录为准（Package/Version/Arch/Size/哈希/Filename），
    镜像缺少的展示/依赖字段从原记录补齐；不保留原 Package 名，避免 dpkg 校验不符"""
    out, got = [], set()
    for line in mrec.strip("\n").split("\n"):
        if not line.strip():
            continue
        if line.startswith(" "):
            out.append(line)
            continue
        k = line.split(":", 1)[0].strip().lower()
        got.add(k)
        out.append("Filename: " + mf["_abs"] if k == "filename" else line)

    orig = {}
    for line in orig_rec.strip("\n").split("\n"):
        if line.startswith(" ") or ":" not in line:
            continue
        k = line.split(":", 1)[0].strip()
        orig.setdefault(k.lower(), (k, line))
    for kl in KEEP_IF_MISSING:
        if kl in got or kl not in orig:
            continue
        k, line = orig[kl]
        if kl == "description":
            ds = " ".join(x.strip() for x in line.split(":", 1)[1].splitlines() if x.strip())
            out.append(k + ": " + ds)
        else:
            out.append(line)
    return "\n".join(out)


def is_broken(fn):
    return any(h in (fn or "") for h in BROKEN_HOSTS)


def is_external(fn):
    """绝对外链（不含本仓库 debs/ 与 Pages 自身）-> 需要继承，否则断源就丢包"""
    fn = (fn or "").strip()
    if fn.startswith("debs/"):
        return False
    if fn.startswith("https://1928408314.github.io"):
        return False
    return fn.startswith("http://") or fn.startswith("https://")


def local_filename(rec, fn):
    lines, done = [], False
    for line in rec.split("\n"):
        if line.startswith("Filename:") and not done:
            lines.append("Filename: debs/" + fn)
            done = True
        else:
            lines.append(line)
    return "\n".join(lines) if done else None


def raw_filename(rec, fn, base):
    lines, done = [], False
    for line in rec.split("\n"):
        if line.startswith("Filename:") and not done:
            lines.append("Filename: " + base + urllib.parse.quote(fn))
            done = True
        else:
            lines.append(line)
    return "\n".join(lines) if done else None


def repair_record(rec, have, midx):
    """单条记录：本地命中 -> 镜像补位（仅失效上游） -> 保留原样。返回 (新记录, 状态)"""
    f = fields(rec)
    fn = basename(f.get("filename"))
    if fn in have:
        return local_filename(rec, fn), "local"
    if is_broken(f.get("filename")):
        m = lookup_mirror(midx, f.get("package"), f.get("architecture"))
        if m:
            return mirror_record(m[0], m[1], rec), "mirror"
    return rec, "keep"


def prev_from_git():
    """make-index.sh 用 apt-ftparchive 直接覆盖 Packages，
    上一版索引只能从仓库 HEAD 取（构建机上是 git checkout）"""
    try:
        out = subprocess.run(["git", "show", "HEAD:Packages"],
                             capture_output=True, timeout=60)
        if out.returncode == 0 and len(out.stdout) > 1000:
            p = os.path.join(CACHE_DIR, "Packages.prev.head")
            open(p, "wb").write(out.stdout)
            return p
    except Exception as e:
        print("  [legacy] git HEAD 读取失败: %s" % e)
    return None


def load_legacy():
    """上一版 Packages + 固化的 legacy 清单里，所有绝对外链记录"""
    recs, seen = [], set()
    prev_paths = [PREV_PACKAGES]
    if not os.path.isfile(PREV_PACKAGES):
        gp = prev_from_git()
        if gp:
            prev_paths = [gp]
    for path in prev_paths + [LEGACY_FILE]:
        if not os.path.isfile(path):
            continue
        txt = open(path, encoding="utf-8", errors="replace").read()
        for rec in txt.split("\n\n"):
            rec = rec.strip("\n")
            f = fields(rec)
            if "package" not in f:
                continue
            fn = f.get("filename")
            # 固化清单本身已经是处理过的成品，整份继承；
            # 上一版 Packages 只继承外链（debs/ 本地记录交给 apt-ftparchive 重生成）
            if path != LEGACY_FILE and not is_external(fn):
                continue
            key = (f.get("package"), f.get("version"), f.get("architecture"))
            if key in seen:
                continue
            seen.add(key)
            recs.append(rec)
    return recs


def main():
    local = open("Packages", encoding="utf-8", errors="replace").read() if os.path.isfile("Packages") else ""
    seen = set()
    for rec in local.split("\n\n"):
        f = fields(rec)
        if "package" in f:
            seen.add((f.get("package"), f.get("version"), f.get("architecture")))

    have = set(os.listdir("debs")) if os.path.isdir("debs") else set()
    midx = build_mirror_index()

    # --- 1) 在线外部源 ---
    for name, url, base in SOURCES:
        try:
            up = fetch(url)
        except Exception as e:
            print("  [%s] 拉取失败: %s" % (name, e))
            continue
        out, added, dup, loc, mir = [], 0, 0, 0, 0
        for rec in up.split("\n\n"):
            rec = rec.strip("\n")
            if not rec.strip():
                continue
            f = fields(rec)
            if "package" not in f or "filename" not in f:
                continue
            key = (f.get("package"), f.get("version"), f.get("architecture"))
            if key in seen:
                dup += 1
                continue
            fn = basename(f["filename"])
            if fn in have:
                newrec = local_filename(rec, fn)
                loc += 1
            else:
                m = lookup_mirror(midx, f.get("package"), f.get("architecture"))
                if m:
                    newrec = mirror_record(m[0], m[1], rec)
                    mir += 1
                else:
                    newrec = raw_filename(rec, fn, base)
            if not newrec:
                continue
            nf = fields(newrec)
            nkey = (nf.get("package"), nf.get("version"), nf.get("architecture"))
            if nkey in seen:
                dup += 1
                continue
            seen.add(nkey)
            out.append(newrec)
            added += 1
        if out:
            with open("Packages", "a", encoding="utf-8") as fh:
                fh.write("\n" + "\n\n".join(out) + "\n")
        print("  [%s] 合并 %d 条 (本地 %d, 镜像 %d, 重复 %d)" % (name, added, loc, mir, dup))

    # --- 2) 外链继承 + 失效上游补位 ---
    legacy = load_legacy()
    stats = {"local": 0, "mirror": 0, "keep": 0}
    fixed, pruned = [], 0
    for rec in legacy:
        key = (fields(rec).get("package"), fields(rec).get("version"), fields(rec).get("architecture"))
        if key in seen:
            pruned += 1
            continue
        newrec, how = repair_record(rec, have, midx)
        nf = fields(newrec)
        nkey = (nf.get("package"), nf.get("version"), nf.get("architecture"))
        if nkey in seen:
            pruned += 1
            continue
        stats[how] += 1
        seen.add(nkey)
        fixed.append(newrec)
    if fixed:
        with open("Packages", "a", encoding="utf-8") as fh:
            fh.write("\n" + "\n\n".join(fixed) + "\n")
    print("  [legacy] 继承 %d 条 (本地 %d, 镜像 %d, 保留原链 %d, 重复跳过 %d)"
          % (len(fixed), stats["local"], stats["mirror"], stats["keep"], pruned))

    # 固化清单，供下次构建；内容没变就不写，避免重复触发
    if fixed:
        body = "\n\n".join(fixed) + "\n"
        old = None
        if os.path.isfile(LEGACY_FILE):
            old = open(LEGACY_FILE, encoding="utf-8", errors="replace").read()
        if old != body:
            d = os.path.dirname(LEGACY_FILE)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(LEGACY_FILE, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            print("  [legacy] 清单已固化 -> %s (%d 条)" % (LEGACY_FILE, len(fixed)))
        else:
            print("  [legacy] 清单未变化")

    tot = sum(1 for b in open("Packages", encoding="utf-8", errors="replace").read().split("\n\n") if "Package:" in b)
    print("  合计 %d 条记录" % tot)
    return 0


if __name__ == "__main__":
    sys.exit(main())