# -*- coding: utf-8 -*-
# 基于 zk chen 的 videoHelper v4 修改，按 2026-12 抓到的真实心跳格式更新
# 改动：cc 改用视频真实 ccid；pg 用本视频 id；补 cards_id/slide/v_url 字段；
#       边发心跳边查进度，从进度接口校正视频时长，直到刷满为止；
#       网络超时自动重试，单个视频出错不影响后面的视频
import time
import random
import string
import re
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

csrftoken = "" #需改成自己的
sessionid = "" #需改成自己的
2
BASE = "https://scut.yuketang.cn"   # 研究生院等其他站点改这里
UV_ID = "2627"                       # 本科 2627，其他学校/学院看 cookie 里的 university_id

VIDEO_LEAF_TYPE = 0
STEP = 5.0            # 每个心跳前进的秒数
BEATS_PER_POST = 50   # 每个请求打包的心跳数
MAX_VIDEO_SECONDS = 4 * 3600

session = requests.Session()
session.headers.update({
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Content-Type': 'application/json',
    'Cookie': 'csrftoken=' + csrftoken + '; sessionid=' + sessionid + '; university_id=' + UV_ID + '; platform_id=3',
    'x-csrftoken': csrftoken,
    'university-id': UV_ID,
    'xtbz': 'cloud',
})
_retry = Retry(total=6, connect=6, read=4, backoff_factor=2,
               status_forcelist=[429, 500, 502, 503, 504], allowed_methods=None)
session.mount("https://", HTTPAdapter(max_retries=_retry))
TIMEOUT = (15, 40)


def get(url, **kw):
    return session.get(url, timeout=TIMEOUT, **kw)


def post(url, **kw):
    return session.post(url, timeout=TIMEOUT, **kw)


def find_key(obj, key):
    """在嵌套的 json 里找第一个名为 key 的非空字段"""
    if isinstance(obj, dict):
        if key in obj and obj[key] not in (None, ""):
            return obj[key]
        for v in obj.values():
            r = find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, key)
            if r is not None:
                return r
    return None


def get_leaf_info(classroom_id, video_id):
    """取视频的 ccid 和时长（时长可能拿不到，之后从进度接口补）"""
    url = f"{BASE}/mooc-api/v1/lms/learn/leaf_info/{classroom_id}/{video_id}/?term=latest&uv_id={UV_ID}"
    r = get(url, headers={'classroom-id': str(classroom_id)})
    try:
        j = r.json()
    except Exception:
        print("leaf_info 返回无法解析：", r.text[:300])
        return None, None
    ccid = find_key(j, "ccid")
    duration = find_key(j, "duration") or find_key(j, "video_length")
    if ccid is None:
        print("leaf_info 里没找到 ccid，返回内容：", r.text[:500])
    try:
        duration = float(duration) if duration else None
    except (TypeError, ValueError):
        duration = None
    return ccid, duration


def get_progress(cid, user_id, classroom_id, video_id):
    """返回 (completed, rate, video_length)，查询失败返回 None"""
    url = (f"{BASE}/video-log/get_video_watch_progress/?cid={cid}&user_id={user_id}"
           f"&classroom_id={classroom_id}&video_type=video&vtype=rate&video_id={video_id}"
           f"&snapshot=1&no_loading=true")
    try:
        data = get(url).json().get("data") or {}
    except Exception:
        return None
    completed = find_key(data, "completed")
    rate = find_key(data, "rate")
    length = find_key(data, "video_length")
    try:
        rate = float(rate) if rate is not None else None
    except (TypeError, ValueError):
        rate = None
    try:
        length = float(length) if length else None
    except (TypeError, ValueError):
        length = None
    return completed, rate, length


def is_done(prog):
    return prog is not None and (str(prog[0]) == "1" or (prog[1] is not None and prog[1] >= 0.999))


def make_beat(et, cp, ts, sq, ctx, duration):
    return {
        "i": 5, "et": et, "p": "web", "n": "ali-cdn.xuetangx.com", "lob": "cloud4",
        "cp": round(cp, 1), "fp": 0, "tp": round(cp, 1), "sp": 1,
        "ts": str(ts), "u": int(ctx["user_id"]), "uip": "",
        "c": int(ctx["cid"]), "v": int(ctx["video_id"]), "skuid": int(ctx["skuid"]),
        "classroomid": int(ctx["classroom_id"]), "cc": ctx["ccid"],
        "d": round(duration, 1), "pg": ctx["pg"], "sq": sq, "t": "video",
        "cards_id": 0, "slide": 0, "v_url": "",
    }


def send_beats(beats):
    r = post(f"{BASE}/video-log/heartbeat/", json={"heart_data": beats})
    m = re.search(r'Expected available in(.+?)second', r.text)
    if m:
        wait = float(m.group(1).strip()) + 0.5
        print(f"  被限流，等待 {wait} 秒")
        time.sleep(wait)
        r = post(f"{BASE}/video-log/heartbeat/", json={"heart_data": beats})
    if r.text.strip() not in ("{}", ""):
        print("  心跳返回：", r.text[:300])


def one_video_watcher(video_id, video_name, cid, user_id, classroom_id, skuid):
    prog = get_progress(cid, user_id, classroom_id, video_id)
    if is_done(prog):
        print(video_name + " 已经学习完毕，跳过")
        return 1
    print(video_name + "，尚未学习，现在开始自动学习")

    ccid, duration = get_leaf_info(classroom_id, video_id)
    if ccid is None:
        print("  拿不到 ccid，跳过这个视频")
        return 0
    if not duration and prog and prog[2]:
        duration = prog[2]
    known = bool(duration)
    if not known:
        duration = 600.0  # 先占位，发完第一批后从进度接口校正

    ctx = {"user_id": user_id, "cid": cid, "video_id": video_id, "skuid": skuid,
           "classroom_id": classroom_id, "ccid": ccid,
           "pg": f"{video_id}_" + ''.join(random.choices(string.ascii_lowercase + string.digits, k=5))}

    ts = int(time.time() * 1000)
    max_ts = int((time.time() + 3600) * 1000)
    sq, cp = 1, 0.0
    first = True
    end_checks = 0

    while True:
        beats = []
        if first:
            beats.append(make_beat("loadeddata", 0, ts, sq, ctx, duration)); sq += 1
            beats.append(make_beat("play", 0, ts, sq, ctx, duration)); sq += 1
            first = False
        for _ in range(BEATS_PER_POST):
            if known and cp >= duration:
                break
            cp = cp + STEP
            if known:
                cp = min(cp, duration)
            ts = min(ts + int(STEP * 1000), max_ts)
            beats.append(make_beat("heartbeat", cp, ts, sq, ctx, duration)); sq += 1
        reached_end = known and cp >= duration
        if reached_end:
            beats.append(make_beat("videoend", duration, ts, sq, ctx, duration)); sq += 1

        send_beats(beats)
        time.sleep(0.6)
        prog = get_progress(cid, user_id, classroom_id, video_id)

        if prog and prog[2] and not known:
            duration, known = prog[2], True
            print(f"  从进度接口拿到视频时长：{duration:.0f} 秒")
            cp = min(cp, duration)

        if prog and prog[1] is not None:
            print(f"  进度：{prog[1] * 100:.1f}%")
        if is_done(prog):
            print(f"  {video_name} 学习完成！")
            return 1

        if reached_end:
            end_checks += 1
            if end_checks >= 3:
                print(f"  已发到视频结尾，但进度停在 {((prog or (0, 0, 0))[1] or 0) * 100:.1f}%，跳过，可稍后重跑")
                return 0
            time.sleep(2)
        if cp > MAX_VIDEO_SECONDS:
            print("  已发送超过 4 小时的心跳仍未完成，跳过")
            return 0


def get_video_ids(course_name, classroom_id, course_sign):
    url = f"{BASE}/mooc-api/v1/lms/learn/course/chapter?cid={classroom_id}&term=latest&uv_id={UV_ID}&sign={course_sign}"
    j = get(url).json()
    videos = {}
    for ch in j["data"]["course_chapter"]:
        for s in ch["section_leaf_list"]:
            for leaf in s.get("leaf_list", [s]):
                if leaf.get("leaf_type") == VIDEO_LEAF_TYPE:
                    videos[leaf["id"]] = leaf["name"]
    print(f"{course_name} 共有 {len(videos)} 个视频")
    return videos


def main():
    r = get(f"{BASE}/edu_admin/check_user_session/")
    m = re.search(r'"user_id":(.+?)}', r.text)
    if not m:
        raise SystemExit("获取不到 user_id，检查 cookie 是否是 " + BASE + " 下的、是否过期")
    user_id = m.group(1).strip()

    r = get(f"{BASE}/mooc-api/v1/lms/user/user-courses/?status=1&page=1&no_page=1&term=latest&uv_id={UV_ID}")
    courses = [{
        "course_name": c["course_name"], "classroom_id": c["classroom_id"],
        "course_sign": c["course_sign"], "sku_id": c["sku_id"], "course_id": c["course_id"],
    } for c in r.json()["data"]["product_list"]]

    for i, c in enumerate(courses):
        print(f"编号：{i + 1} 课名：{c['course_name']}")
    n = int(input("你想刷哪门课呢？请输入编号。输入0表示全部课程都刷一遍\n"))
    targets = courses if n == 0 else [courses[n - 1]]

    test_one = input("先只试第一个未完成的视频？(y/n)\n").strip().lower() == "y"
    ok, failed = 0, []
    for c in targets:
        try:
            videos = get_video_ids(c["course_name"], c["classroom_id"], c["course_sign"])
        except Exception as e:
            print(f"获取 {c['course_name']} 的视频列表失败：{e}")
            continue
        for vid, name in videos.items():
            try:
                res = one_video_watcher(vid, name, c["course_id"], user_id, c["classroom_id"], c["sku_id"])
            except Exception as e:
                print(f"  {name} 出错（{type(e).__name__}），跳过：{e}")
                res = 0
            if res:
                ok += 1
            else:
                failed.append(name)
            if test_one:
                print("试跑结束，去网页刷新看看这个视频的进度")
                return

    print(f"\n全部结束：完成 {ok} 个，未完成 {len(failed)} 个")
    for name in failed:
        print("  未完成：", name)
    if failed:
        print("未完成的直接重新运行脚本即可，已完成的会自动跳过")


if __name__ == "__main__":
    main()
