"""
디시인사이드 게시글 목록 / URL 기반 댓글 조회기 (셀레니움 없음 · Python 표준 라이브러리 전용)

실행 방법:
    python scratch/dc_comment_reader.py
"""
import html as html_lib
import http.cookiejar
import json
import re
import urllib.parse
import urllib.request

UA_PC = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
DEFAULT_GALLERY_ID = "rescene1"


def make_opener():
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    return opener, cj


def parse_dc_url(raw_url: str) -> tuple[str, int, str]:
    """
    디시인사이드 PC/모바일 URL에서 (gallery_id, post_id, gall_type) 추출.
    - 마이너 갤러리: gall_type='M'
    - 미니 갤러리:   gall_type='MI'
    - 일반 갤러리:   gall_type='G'
    """
    url = raw_url.strip()
    # 1) 모바일 URL: https://m.dcinside.com/board/{id}/{no}
    m_mob = re.search(r"m\.dcinside\.com/board/([^/?#]+)/(\d+)", url)
    if m_mob:
        return m_mob.group(1), int(m_mob.group(2)), "M"

    # 2) PC URL: https://gall.dcinside.com/(mgallery|mini)?/board/view/?id=...&no=...
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    gall_id = (qs.get("id") or [""])[0].strip()
    no_str = (qs.get("no") or [""])[0].strip()
    if not gall_id or not no_str.isdigit():
        raise ValueError("올바른 디시인사이드 게시글 URL이 아닙니다. (id, no 파라미터 확인)")

    path = parsed.path.lower()
    if "/mgallery/" in path:
        gall_type = "M"
    elif "/mini/" in path:
        gall_type = "MI"
    else:
        gall_type = "G"
    return gall_id, int(no_str), gall_type


def build_view_url(gallery_id: str, post_id: int, gall_type: str = "M") -> str:
    if gall_type == "M":
        return f"https://gall.dcinside.com/mgallery/board/view/?id={gallery_id}&no={post_id}"
    if gall_type == "MI":
        return f"https://gall.dcinside.com/mini/board/view/?id={gallery_id}&no={post_id}"
    return f"https://gall.dcinside.com/board/view/?id={gallery_id}&no={post_id}"


def fetch_list_page(gallery_id: str = DEFAULT_GALLERY_ID, page: int = 1, limit: int = 30) -> list[dict]:
    """마이너 갤러리 목록 첫 페이지 글 목록 조회 (공지 제외)"""
    opener, _ = make_opener()
    url = f"https://gall.dcinside.com/mgallery/board/lists/?id={gallery_id}&page={page}"
    req = urllib.request.Request(url, headers={"User-Agent": UA_PC, "Accept-Language": "ko-KR,ko;q=0.9"})
    with opener.open(req, timeout=8) as resp:
        h = resp.read().decode("utf-8", errors="ignore")

    posts = []
    rows = re.findall(r'<tr class="ub-content us-post[^"]*" data-no="(\d+)"(.*?)</tr>', h, re.DOTALL)
    for no, body in rows:
        if "icon_notice" in body:
            continue
        tit_m = re.search(r'<td class="gall_tit[^"]*".*?<a[^>]*>(.*?)</a>', body, re.DOTALL)
        if not tit_m:
            continue
        title = html_lib.unescape(re.sub(r"<[^>]+>", "", tit_m.group(1))).strip()
        rep_m = re.search(r'reply_num[^>]*>\[(\d+)', body)
        reply_cnt = int(rep_m.group(1)) if rep_m else 0
        nick_m = re.search(r'data-nick="([^"]*)"', body)
        nick = html_lib.unescape(nick_m.group(1)).strip() if nick_m else "ㅇㅇ"
        posts.append({
            "post_id": int(no),
            "title": title,
            "reply_count": reply_cnt,
            "nickname": nick,
        })
        if len(posts) >= limit:
            break
    return posts


def fetch_post_comments(gallery_id: str, post_id: int, gall_type: str = "M") -> tuple[str, list[dict]]:
    """
    1단계: PC 원글 GET으로 제목 + e_s_n_o 토큰 + ci_c 쿠키 확보
    2단계: /board/comment/ AJAX POST로 전체 페이지 댓글 JSON 수집
    """
    opener, cj = make_opener()
    view_url = build_view_url(gallery_id, post_id, gall_type)
    req = urllib.request.Request(
        view_url,
        headers={"User-Agent": UA_PC, "Accept-Language": "ko-KR,ko;q=0.9"},
    )
    with opener.open(req, timeout=8) as resp:
        final_url = resp.geturl() or view_url
        h = resp.read().decode("utf-8", errors="ignore")

    # 모바일 URL로 들어와 마이너/일반/미니가 리다이렉트된 경우 gall_type 자동 보정
    if "/mgallery/" in final_url:
        gall_type = "M"
    elif "/mini/" in final_url:
        gall_type = "MI"
    elif "/board/view/" in final_url:
        gall_type = "G"

    tit_m = re.search(r'<span class="title_subject">(.*?)</span>', h, re.DOTALL)
    title = html_lib.unescape(re.sub(r"<[^>]+>", "", tit_m.group(1))).strip() if tit_m else f"#{post_id}"

    es_m = re.search(r'name="e_s_n_o"\s+value="([^"]+)"', h)
    esno = es_m.group(1) if es_m else ""
    ci_c = next((c.value for c in cj if c.name == "ci_c"), "")

    all_comments = []
    seen_ids = set()
    page = 1
    while True:
        payload = urllib.parse.urlencode({
            "id": gallery_id,
            "no": str(post_id),
            "cmt_id": gallery_id,
            "cmt_no": str(post_id),
            "focus_cno": "",
            "focus_pno": "",
            "e_s_n_o": esno,
            "comment_page": str(page),
            "sort": "D",
            "prevCnt": "0",
            "board_type": "",
            "_GALLTYPE_": gall_type,
            "ci_t": ci_c,
        }).encode("utf-8")

        creq = urllib.request.Request(
            "https://gall.dcinside.com/board/comment/",
            data=payload,
            headers={
                "User-Agent": UA_PC,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": final_url,
            },
        )
        with opener.open(creq, timeout=8) as cresp:
            data = json.loads(cresp.read().decode("utf-8", errors="ignore"))

        cmts = data.get("comments") or []
        if not cmts:
            break

        added = 0
        for c in cmts:
            cid = int(c.get("no") or 0)
            if cid <= 0 or cid in seen_ids or c.get("del_yn") == "Y":
                continue
            seen_ids.add(cid)
            added += 1
            raw_memo = str(c.get("memo") or "")
            if "written_dccon" in raw_memo or "dccon" in raw_memo:
                memo = "[디시콘]"
            else:
                memo = html_lib.unescape(
                    re.sub(r"<[^>]+>", " ", re.sub(r"<br\s*/?>", "\n", raw_memo, flags=re.I))
                ).strip()
                memo = re.sub(r"[ \t]+", " ", memo)
            all_comments.append({
                "no": cid,
                "nickname": html_lib.unescape(str(c.get("name") or "ㅇㅇ")).strip(),
                "author_code": str(c.get("user_id") or c.get("ip") or "").strip(),
                "memo": memo,
                "reg_date": str(c.get("reg_date") or "").strip(),
                "is_reply": int(c.get("depth") or 0) > 0,
            })

        total_cnt = int(data.get("total_cnt") or 0)
        if added == 0 or len(seen_ids) >= total_cnt or page >= 20:
            break
        page += 1

    return title, all_comments


def print_comments(post_id: int, title: str, comments: list[dict]):
    print("\n" + "=" * 68)
    print(f"📌 #{post_id} {title}  (댓글 {len(comments)}개)")
    print("=" * 68)
    if not comments:
        print("  (등록된 댓글이 없습니다)")
    else:
        for i, c in enumerate(comments, 1):
            indent = "   ↳ " if c["is_reply"] else f"{i:2d}. "
            code_part = f"({c['author_code']})" if c["author_code"] else ""
            print(f"{indent}[{c['nickname']}{code_part}] {c['memo']}  ({c['reg_date']})")
    print("=" * 68 + "\n")


def main():
    while True:
        print("\n=== 디시인사이드 댓글 조회기 ===")
        print("1. 리센느 갤러리 첫 번째 페이지 긁어오기")
        print("2. URL 직접 입력하기")
        print("0. 종료")
        choice = input("번호 선택 > ").strip()

        if choice == "0":
            print("종료합니다.")
            break

        elif choice == "1":
            try:
                posts = fetch_list_page(DEFAULT_GALLERY_ID, page=1, limit=30)
            except Exception as e:
                print(f"⚠️ 목록을 불러오지 못했습니다: {e}")
                continue

            print(f"\n--- 리센느 갤러리 1페이지 ({len(posts)}건) ---")
            for idx, p in enumerate(posts, 1):
                rep = f" [{p['reply_count']}]" if p["reply_count"] > 0 else ""
                print(f"{idx:2d}. {p['title']}{rep}  - {p['nickname']} (#{p['post_id']})")

            sel = input("\n몇 번 글의 댓글을 읽어올까요? (0: 뒤로가기) > ").strip()
            if not sel.isdigit() or int(sel) == 0:
                continue
            idx = int(sel)
            if not (1 <= idx <= len(posts)):
                print("⚠️ 목록에 없는 번호입니다.")
                continue
            target = posts[idx - 1]
            try:
                title, comments = fetch_post_comments(DEFAULT_GALLERY_ID, target["post_id"], "M")
                print_comments(target["post_id"], title, comments)
            except Exception as e:
                print(f"⚠️ 댓글을 불러오지 못했습니다: {e}")

        elif choice == "2":
            raw_url = input("디시 게시글 URL 입력 > ").strip()
            if not raw_url:
                continue
            try:
                gall_id, post_id, gall_type = parse_dc_url(raw_url)
                title, comments = fetch_post_comments(gall_id, post_id, gall_type)
                print_comments(post_id, title, comments)
            except Exception as e:
                print(f"⚠️ 조회 실패: {e}")

        else:
            print("⚠️ 1, 2, 0 중에서 선택해 주세요.")


if __name__ == "__main__":
    main()
