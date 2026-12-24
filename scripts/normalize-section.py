#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一插件分类：把 Packages 里的 Section 归一化成固定中文分类。

判定顺序：
1) SECTION_MAP —— 原始来源里语义明确的 Section 直接映射
2) 已经是目标分类名 —— 保持不动（幂等）；「越狱工具 / 破解与解锁」除外，每轮按规则重算
3) NAME_RULES —— 只看 Name + Package 的强特征词（避开「支持巨魔」「进安全模式」这类
   满篇都有的描述广告语）
4) RULES —— Name + Package + Description 的关键词，自上而下先命中先归位
5) 命中不了落「其他」
"""
import os
import sys
import json

SECTION_MAP = {
    "系统增强": "系统增强",
    "系统美化": "界面美化",
    "微信插件": "应用增强",
    "抖音插件": "应用增强",
    "插件依赖": "越狱依赖",
    "自研插件": "自研插件",
    "分屏插件": "多任务与分屏",
    "手势键盘": "键盘与输入",
    "控制中心": "控制中心",
    "灵动岛": "状态栏与灵动岛",
    "嗨-付费": "破解与解锁",
    "通知": "锁屏与通知",
    "通话": "网络与通讯",
}

VAGUE = {
    "杂七杂八", "软件破解", "Tweaks", "tweaks", "工具", "实用工具",
    "zqbb Tweaks", "zqbb tweaks", "Hello系列", "其他", "Misc", "misc", "Utilities", " ",
}

# 强特征：只匹配 Name + Package
NAME_RULES = [
    ("越狱工具", ["巨魔", "trollstore", "系统信息", "system info", "插件备份", "tweaktool",
                 "tweak tool", "cocoatop", "installedpackages", "appdata", "filza",
                 "apps manager", "进程管理", "掉签", "antirevoke", "签名"]),
    ("破解与解锁", ["破解", "crack", "keygen", "注册机", "解锁"]),
]

RULES = [
    ("应用增强", ["微信", "wechat", "qq", "抖音", "douyin", "tiktok", "闲鱼",
                 "bilibili", "哔哩", "b站", "小红书", "支付宝", "淘宝", "微博", "telegram",
                 "快手", "网易云", "酷狗", "贴吧", "知乎", "美团", "高德", "钉钉", "soul"]),
    ("越狱依赖", ["依赖", "dependency", "substrate", "基板", "preferenceloader", "libhooker",
                 "ellekit", "运行库", "rootless-compat", "roothide-compat", "开源库"]),
    ("多任务与分屏", ["多任务", "分屏", "画中画", "悬浮窗", "小窗", "splitview",
                     "switcher", "后台切换", "台前调度"]),
    ("控制中心", ["控制中心", "control center", "controlcenter", "prysm", "bigsurcenter",
                 "ccmodules", "ccsupport", "ccvibration", "cc 模块", "cc图标", "cc开关"]),
    ("锁屏与通知", ["锁屏", "lock screen", "lockscreen", "通知", "notification", "弹窗",
                   "alert", "闹钟", "alarm", "横幅", "banner", "来电", "息屏", "aod", "唤醒"]),
    ("状态栏与灵动岛", ["状态栏", "status bar", "statusbar", "灵动岛", "dynamic island",
                       "island", "上岛", "网速", "运营商", "carrier", "信号"]),
    ("主屏幕与图标", ["主屏幕", "图标", "icon", "角标", "badge", "文件夹", "folder", "dock",
                     "桌面", "桌宠", "app 库", "appdrawer", "布局", "小组件", "widget",
                     "启动器", "底栏", "小白条", "home bar", "软件数量", "installed apps",
                     "27home"]),
    ("键盘与输入", ["键盘", "keyboard", "输入法", "输入", "打字", "光标", "剪贴板", "剪贴",
                   "剪切板", "粘贴板", "clipboard", "copylog"]),
    ("电池与充电", ["电池", "battery", "充电", "charge", "电量", "百分比", "省电", "健康度"]),
    ("性能与温控", ["性能", "加速", "温控", "降频", "帧率", "fps", "120hz", "刷新率",
                   "内存", "cpu", "超频", "speed", "负载"]),
    ("网络与通讯", ["网络", "wifi", "wi-fi", "代理", "proxy", "vpn", "热点", "sim",
                   "电话", "通话", "短信", "屏蔽广告", "广告拦截", "去广告", "净化",
                   "hosts", "dns", "放行", "测速", "carplay"]),
    ("音频与录屏", ["音频", "audio", "录音", "录屏", "screen record", "音量", "声音",
                   "耳机", "airpods", "音乐", "music", "媒体", "播放", "hifi",
                   "铃声", "音效", "均衡器", "音谱"]),
    ("相机与相册", ["相机", "camera", "相册", "photo", "拍照", "gallery", "视频拍摄",
                   "虚拟摄像头", "vcam"]),
    ("游戏相关", ["游戏", "game", "加速器", "瞄准", "外挂", "辅助瞄准", "帧数"]),
    ("隐私与安全", ["隐私", "privacy", "加密", "隐藏", "hide", "密码", "passcode",
                   "权限", "定位", "认证", "auth", "私密", "骚", "应用锁", "防止"]),
    ("自动化与手势", ["手势", "gesture", "自动化", "脚本", "连点", "autotouch", "按键",
                     "宏", "macro", "滑动", "scroll", "自动", "touch", "快捷键", "快捷指令",
                     "快捷方式"]),
    ("破解与解锁", ["内购", "会员", "授权", "vip", "完整版", "付费", "高级版", "去限制",
                   "激活码"]),
    # 第三方 App 的 hook/净化类兜底（不含「优化」这类会和性能插件撞的词）
    ("应用增强", ["屏蔽越狱", "越狱检测", "去开屏", "开屏", "优惠券", "网盘", "浏览器",
                 "小说", "头条", "京东", "百度", "番茄", "皮皮虾", "茅台", "比亚迪",
                 "消消乐", "视频下载", "短视频", "testflight", "flex", "伪造设备",
                 "设备型号", "回收站", "配对", "阅读"]),
    ("界面美化", ["美化", "theme", "主题", "字体", "font", "毛玻璃", "blur", "透明",
                 "颜色", "color", "圆角", "动画", "animation", "深色", "dark", "浅色",
                 "壁纸", "wallpaper", "设置美化", "ui", "气泡", "弹窗美化", "符号", "siri",
                 "液态玻璃", "插件归类", "设置分类"]),
    ("系统增强", ["亮度", "手电筒", "开关", "haptic", "触感", "震动", "声音反馈",
                 "双击", "单击", "特效", "息屏显示", "时间", "电池健康"]),
]

TARGETS = (set(SECTION_MAP.values()) | {c for c, _ in RULES} | {c for c, _ in NAME_RULES}
           | {"其他"}) - {"越狱工具", "破解与解锁"}


def fields(rec):
    d = {}
    for line in rec.split("\n"):
        if line.startswith(" ") or ":" not in line:
            continue
        k = line.split(":", 1)[0].strip()
        d[k.lower()] = line.split(":", 1)[1].strip()
    return d


def classify(name, pkg, desc):
    nm = " ".join([name or "", pkg or ""]).lower()
    for cat, kws in NAME_RULES:
        for kw in kws:
            if kw.lower() in nm:
                return cat
    hay = " ".join([name or "", pkg or "", desc or ""]).lower()
    for cat, kws in RULES:
        for kw in kws:
            if kw.lower() in hay:
                return cat
    return "其他"


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "Packages"
    txt = open(path, encoding="utf-8", errors="replace").read()
    recs = [b.strip("\n") for b in txt.split("\n\n") if b.strip() and "Package:" in b]
    stat, out = {}, []
    for rec in recs:
        f = fields(rec)
        sec = (f.get("section") or "").strip()
        new = SECTION_MAP.get(sec)
        if not new and sec in TARGETS:
            new = sec
        if not new:
            new = classify(f.get("name"), f.get("package"), f.get("description"))
        stat[new] = stat.get(new, 0) + 1
        lines, done = [], False
        for line in rec.split("\n"):
            if line.startswith("Section:") and not done:
                lines.append("Section: " + new)
                done = True
            else:
                lines.append(line)
        if not done:
            lines.append("Section: " + new)
        out.append("\n".join(lines))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n\n".join(out) + "\n")
    print("  分类结果：" + json.dumps(stat, ensure_ascii=False))
    print("  共 %d 条，%d 个分类" % (len(out), len(stat)))
    return 0


if __name__ == "__main__":
    sys.exit(main())