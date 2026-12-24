#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把外部源索引合并进本仓库 Packages（多源）、修复失效链接、并清理死链。

阶段：
1) apt-ftparchive 已生成本地 debs/ 记录（脚本启动时读入 Packages 作为底稿）
2) 在线外部源（SOURCES）合并；本地没命中且回落镜像（MIRRORS）有同
   (Package, Architecture) 的包 -> 整条改用镜像（Version/Size/哈希/Filename 以镜像为准，
   展示/依赖字段从原记录补齐）。上游 debs 被清空造成的 404 直接改指作者官方源
3) 继承（legacy）：从 /tmp/Packages.prev（构建机 = git 历史里最完整的那版 Packages）
   或 scripts/legacy-mowang.txt 取绝对外链记录，避免外部索引拉不到时整源缩水
4) 死链清理：
   - 认定失效的上游（BROKEN_HOSTS，如 mowang raw 已整目录清空）且镜像补不到 -> 直接丢弃
   - PROBE_EXTERNAL=1 时对剩余外链做 Range 探测；失败的先试镜像，仍失败则丢弃。
     失败率 > 50% 视为探测本身不可靠（网络/被墙），本次放弃探测删除，避免误删整源
5) 全量重写 Packages（不再 append），并把清理后的外链清单固化到 scripts/legacy-mowang.txt
"""
import os, sys, re, subprocess, urllib.request, urllib.error, urllib.parse
from concurrent.futures import ThreadPoolExecutor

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

# 已被清空/整体 404 的上游文件根
BROKEN_HOSTS = (
    "raw.githubusercontent.com/mowang7426/mowang/",
)

PREV_PACKAGES = os.environ.get("PREV_PACKAGES", "/tmp/Packages.prev")
LEGACY_FILE = "scripts/legacy-mowang.txt"
PROBE = os.environ.get("PROBE_EXTERNAL", "0") == "1"

CACHE_DIR = "/tmp"
KEEP_IF_MISSING = ("name", "description", "depends", "pre-depends", "conflicts",
                   "replaces", "provides", "section", "author", "maintainer",
                   "icon", "depiction", "sileodepiction", "modern depiction",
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


def is_broken(fn):
    return any(h in (fn or "") for h in BROKEN_HOSTS)


def is_external(fn):
    """绝对外链（不含本仓库 debs/ 与 Pages 自身）"""
    fn = (fn or "").strip()
    if fn.startswith("debs/"):
        return False
    if fn.startswith("https://1928408314.github.io"):
        return False
    return fn.startswith("http://") or fn.startswith("https://")


def build_mirror_index():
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
    if a.endswith("arm64e"):
        for cand in (pkg + ".roothide", pkg + "-roothide", pkg.replace(".roothide", "")):
            hit = idx.get((cand.lower(), a))
            if hit:
                return hit
    if a in ("iphoneos-arm64", "iphoneos-arm"):
        for alt in ("iphoneos-arm64", "iphoneos-arm"):
            hit = idx.get((pkg.lower(), alt))
            if hit:
                return hit
    return None


def mirror_record(mf, mrec, orig_rec):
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
    """本地命中 -> 镜像补位（失效上游优先）-> 原样。返回 (新记录|None, 状态)"""
    f = fields(rec)
    fn = basename(f.get("filename"))
    if fn in have:
        return local_filename(rec, fn), "local"
    if is_broken(f.get("filename")):
        m = lookup_mirror(midx, f.get("package"), f.get("architecture"))
        if m:
            return mirror_record(m[0], m[1], rec), "mirror"
        return None, "drop"
    return rec, "keep"


def probe(url, timeout=15):
    """Range GET 探测：任何 2xx/3xx 都算活"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8", "Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 400
    except urllib.error.HTTPError as e:
        return e.code in (200, 206, 301, 302, 303, 307, 308)
    except Exception:
        return False


def probe_all(urls, workers=24):
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return dict(zip(urls, ex.map(probe, urls)))


def prev_source():
    if os.path.isfile(LEGACY_FILE):
        return [LEGACY_FILE]
    if os.path.isfile(PREV_PACKAGES):
        return [PREV_PACKAGES]
    try:
        out = subprocess.run(["git", "show", "HEAD:Packages"], capture_output=True, timeout=60)
        if out.returncode == 0 and len(out.stdout) > 1000:
            p = os.path.join(CACHE_DIR, "Packages.prev.head")
            open(p, "wb").write(out.stdout)
            return [p]
    except Exception as e:
        print("  [legacy] git HEAD 读取失败: %s" % e)
    return []


def load_legacy():
    recs, seen = [], set()
    for path in prev_source():
        txt = open(path, encoding="utf-8", errors="replace").read()
        for rec in txt.split("\n\n"):
            rec = rec.strip("\n")
            f = fields(rec)
            if "package" not in f or not is_external(f.get("filename")):
                continue
            key = (f.get("package"), f.get("version"), f.get("architecture"))
            if key in seen:
                continue
            seen.add(key)
            recs.append(rec)
    return recs


def main():
    base = open("Packages", encoding="utf-8", errors="replace").read() if os.path.isfile("Packages") else ""
    recs, seen = [], set()
    for rec in base.split("\n\n"):
        rec = rec.strip("\n")
        if not rec.strip():
            continue
        f = fields(rec)
        if "package" not in f:
            continue
        recs.append(rec)
        seen.add((f.get("package"), f.get("version"), f.get("architecture")))

    have = set(os.listdir("debs")) if os.path.isdir("debs") else set()
    midx = build_mirror_index()

    # --- 1) 在线外部源 ---
    for name, url, src_base in SOURCES:
        try:
            up = fetch(url)
        except Exception as e:
            print("  [%s] 拉取失败: %s" % (name, e))
            continue
        added = dup = loc = mir = 0
        for rec in up.split("\n\n"):
            rec = rec.strip("\n")
            if not rec.strip():
                continue
            f = fields(rec)
            if "package" not in f or "filename" not in f:
                continue
            if (f.get("package"), f.get("version"), f.get("architecture")) in seen:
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
                    newrec = raw_filename(rec, fn, src_base)
            if not newrec:
                continue
            nf = fields(newrec)
            nkey = (nf.get("package"), nf.get("version"), nf.get("architecture"))
            if nkey in seen:
                dup += 1
                continue
            seen.add(nkey)
            recs.append(newrec)
            added += 1
        print("  [%s] 合并 %d 条 (本地 %d, 镜像 %d, 重复 %d)" % (name, added, loc, mir, dup))

    # --- 2) 外链继承 ---
    stats = {"local": 0, "mirror": 0, "keep": 0, "drop": 0}
    pruned = 0
    for rec in load_legacy():
        f = fields(rec)
        key = (f.get("package"), f.get("version"), f.get("architecture"))
        if key in seen:
            pruned += 1
            continue
        newrec, how = repair_record(rec, have, midx)
        stats[how] += 1
        if not newrec:
            continue
        nf = fields(newrec)
        nkey = (nf.get("package"), nf.get("version"), nf.get("architecture"))
        if nkey in seen:
            pruned += 1
            continue
        seen.add(nkey)
        recs.append(newrec)
    print("  [legacy] 继承 (本地 %d, 镜像 %d, 保留 %d, 丢弃死链 %d, 重复 %d)"
          % (stats["local"], stats["mirror"], stats["keep"], stats["drop"], pruned))

    # --- 3) 探测外链，失败的清掉（带整体不可靠保护） ---
    if PROBE:
        urls = [fields(r).get("filename") for r in recs if is_external(fields(r).get("filename"))]
        urls = list(dict.fromkeys(urls))
        print("  [probe] 探测 %d 条外链..." % len(urls))
        res = probe_all(urls)
        dead = [u for u in urls if not res.get(u)]
        rate = (len(dead) / len(urls)) if urls else 0
        if rate > 0.5:
            print("  [probe] 失败率 %.0f%% > 50%%，判定为探测环境不可靠，本次不删除" % (rate * 100))
        else:
            out, fixed2, dropped = [], 0, 0
            for rec in recs:
                f = fields(rec)
                fn = f.get("filename")
                if is_external(fn) and not res.get(fn):
                    m = lookup_mirror(midx, f.get("package"), f.get("architecture"))
                    if m:
                        out.append(mirror_record(m[0], m[1], rec))
                        fixed2 += 1
                    else:
                        dropped += 1
                    continue
                out.append(rec)
            recs = out
            print("  [probe] 死链 %d 条：镜像救回 %d，删除 %d" % (len(dead), fixed2, dropped))

    # --- 4) 全量重写 + 固化外链清单 ---
    recs.sort(key=lambda r: (fields(r).get("package") or "", fields(r).get("architecture") or ""))
    with open("Packages", "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n\n".join(recs) + "\n")

    legacy_body = "\n\n".join([r for r in recs if is_external(fields(r).get("filename"))]) + "\n"
    old = open(LEGACY_FILE, encoding="utf-8", errors="replace").read() if os.path.isfile(LEGACY_FILE) else None
    if old != legacy_body:
        d = os.path.dirname(LEGACY_FILE)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(LEGACY_FILE, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(legacy_body)
        print("  [legacy] 外链清单已固化 (%d 条)" % (legacy_body.count("\nPackage: ") + legacy_body.startswith("Package: ")))
    else:
        print("  [legacy] 清单未变化")

    print("  合计 %d 条记录" % len(recs))
    return 0


if __name__ == "__main__":
    sys.exit(main())