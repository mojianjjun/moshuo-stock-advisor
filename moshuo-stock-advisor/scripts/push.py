#!/usr/bin/env python3
"""简报通用推送：读一份 Markdown 简报，按「## 章节」切块后全量推送飞书与钉钉，不删内容。

用法：python3 push.py <简报.md 或 YYYY-MM-DD> [--dir .] [--config config.json] [--title 标题]
                                    [--dry-run] [--only feishu|dingtalk]
- 飞书：text 消息，每块 ≤ 3800 字（上限 4000），在章节边界切分；
- 钉钉：markdown，实时 HMAC-SHA256 加签，每块 ≤ 3500 字，建议卡（第一个章节）单独一条；
- 凭据从 config.json 读取（建议权限 600），不写死在脚本或任务卡里；格式见 assets/config.example.json。
- 只传 <日期> 时在 --dir 下找 <日期>.md。
退出码：0 全部成功；1 有渠道失败（具体原因已打印）。
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
FEISHU_MAX, DING_MAX = 3800, 3500


def cfg(path):
    with open(path, encoding="utf-8") as fp:
        return json.load(fp)


def post(url, body):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8")


def send_text(c, title, text, only=None):
    """发送一条短文本到飞书（text）与钉钉（markdown），供 monitor.py 等复用。返回 [(渠道, 成功, 响应或错误)]。"""
    out = []
    if only in (None, "feishu"):
        try:
            r = post(c["feishu_hook"], {"msg_type": "text", "content": {"text": f"【{title}】\n{text}"}})
            out.append(("feishu", '"code":0' in r, r))
        except Exception as e:  # noqa
            out.append(("feishu", False, repr(e)))
    if only in (None, "dingtalk"):
        ts = str(round(time.time() * 1000))
        raw = hmac.new(c["ding_secret"].encode(), f"{ts}\n{c['ding_secret']}".encode(), hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(raw).decode())
        url = f"https://oapi.dingtalk.com/robot/send?access_token={c['ding_token']}&timestamp={ts}&sign={sign}"
        try:
            r = post(url, {"msgtype": "markdown", "markdown": {"title": title[:40], "text": text}})
            out.append(("dingtalk", '"errcode":0' in r, r))
        except Exception as e:  # noqa
            out.append(("dingtalk", False, repr(e)))
    return out


def sections(path):
    text = open(path, encoding="utf-8").read().strip()
    m = re.search(r"^# (.+)$", text, re.M)
    title = m.group(1).strip() if m else os.path.basename(path)
    head = text[: m.start()] if m else ""
    lead = text[m.end(): next((x.start() for x in re.finditer(r"^## ", text, re.M)), len(text))].strip() if m else ""
    parts = re.split(r"(?m)^## ", text)[1:] if m else [re.sub(r"(?m)^## ", "", text)]
    return title, (head + "\n" + lead).strip(), ["## " + p.strip() for p in parts]


def chunk(secs, limit):
    """按章节聚合，单章节超限再按空行/行切。"""
    out, cur = [], ""
    for s in secs:
        pieces = [s] if len(s) <= limit else split_long(s, limit)
        for p in pieces:
            if cur and len(cur) + len(p) + 2 > limit:
                out.append(cur)
                cur = ""
            cur = (cur + "\n\n" + p).strip() if cur else p
    if cur:
        out.append(cur)
    return out


def split_long(s, limit):
    lines, out, cur = s.splitlines(), [], ""
    for ln in lines:
        while len(ln) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(ln[:limit])
            ln = ln[limit:]
        if cur and len(cur) + len(ln) + 1 > limit:
            out.append(cur)
            cur = ""
        cur = (cur + "\n" + ln).strip()
    if cur:
        out.append(cur)
    return out


def to_text(md):
    t = re.sub(r"^#{1,6}\s*", "", md, flags=re.M)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 \2", t)
    t = re.sub(r"(\*\*|`)(.+?)\1", r"\2", t)
    return t


def main():
    ap = argparse.ArgumentParser(description="简报推送（飞书 text + 钉钉 markdown 加签）")
    ap.add_argument("target", nargs="?", default=time.strftime("%Y-%m-%d"), help="简报文件路径，或日期（在 --dir 下找 <日期>.md）")
    ap.add_argument("--dir", default=".", help="简报所在目录")
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"), help="凭据文件")
    ap.add_argument("--title", help="消息标题，默认取简报的一级标题")
    ap.add_argument("--dry-run", action="store_true", help="只切块预览，不发送")
    ap.add_argument("--only", choices=["feishu", "dingtalk"], help="只推某一个渠道")
    a = ap.parse_args()
    day, flags, only = a.target, sys.argv[1:], a.only
    path = a.target if os.path.exists(a.target) else os.path.join(a.dir, f"{a.target}.md")
    title, lead, secs = sections(path)
    if a.title:
        title = a.title
    fe = chunk([lead + "\n\n" + secs[0]] + secs[1:], FEISHU_MAX) if secs else [lead]
    fe = [to_text(f"【{title}】\n\n{c}" if i == 0 else f"【{title}（{i + 1}/{len(fe)}）】\n\n{c}") for i, c in enumerate(fe)]
    ding = chunk([lead + "\n\n" + secs[0]] + secs[1:], DING_MAX) if secs else [lead]
    ding = [f"#### {title}" + (f"（{i + 1}/{len(ding)}）" if len(ding) > 1 else "") + "\n\n" + c for i, c in enumerate(ding)]
    print(f"PARSED: {len(secs)} sections; FEISHU {len(fe)} msgs {[len(c) for c in fe]}; DINGTALK {len(ding)} msgs {[len(c) for c in ding]}")
    for c in secs:
        print("  -", c.splitlines()[0][:60])
    if "--dry-run" in flags:
        print("--- FEISHU[0] head ---\n" + fe[0][:400])
        return 0

    c = cfg(a.config)
    ok = True
    if only in (None, "feishu"):
        for i, msg in enumerate(fe, 1):
            try:
                r = post(c["feishu_hook"], {"msg_type": "text", "content": {"text": msg}})
                print(f"FEISHU {i}/{len(fe)} OK len={len(msg)} {r}")
                ok &= '"code":0' in r
            except Exception as e:  # noqa
                ok = False
                print(f"FEISHU {i}/{len(fe)} FAIL: {e!r}")
            time.sleep(1)
    if only in (None, "dingtalk"):
        ts = str(round(time.time() * 1000))
        raw = hmac.new(c["ding_secret"].encode(), f"{ts}\n{c['ding_secret']}".encode(), hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(raw).decode())
        url = f"https://oapi.dingtalk.com/robot/send?access_token={c['ding_token']}&timestamp={ts}&sign={sign}"
        for i, msg in enumerate(ding, 1):
            try:
                r = post(url, {"msgtype": "markdown", "markdown": {"title": title[:40], "text": msg}})
                print(f"DINGTALK {i}/{len(ding)} OK len={len(msg)} {r}")
                ok &= '"errcode":0' in r
            except Exception as e:  # noqa
                ok = False
                print(f"DINGTALK {i}/{len(ding)} FAIL: {e!r}")
            time.sleep(1.5)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
