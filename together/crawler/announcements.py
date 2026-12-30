import requests
from together.crawler import http as public_http
from together.crawler.http import get as http_get
from bs4 import BeautifulSoup
import os
from urllib.parse import urljoin, urlparse
from together.config import HTTP_TIMEOUT
import re
import time
from contextvars import ContextVar
from concurrent.futures import TimeoutError as FutureTimeout
import urllib3
from together.notices.history import recent_title
from together.notices.intelligence.metadata import extract_metadata
from together.notices.intelligence.quality import clean_text
from together.operations.state import record_board_result, record_board_deferred
from together.operations.events import event
from together.crawler.files import download_attachment, sanitize_filename
from together.config import BASE_DIR

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

"""
사이트 html 양식에 따라 경우를 나눔
경우 1 : 나머지 모든 공지사항 url
경우 2 : 기계공학부 공지사항
경우 3 : 대학공지
경우 4 : 신규 사이트 템플릿 (2026.03)
"""


class Announcement:
    def __init__(
        self,
        title: str,
        content_html: str,
        content_text: str,
        notice_board_name: str,
        url: str,
        files: list,
        metadata=None,
    ):
        self.title = title
        self.original_title = title
        self.metadata = metadata or {}
        self.url = url
        self.content_html = content_html
        self.content_text = content_text
        self.notice_board_name = notice_board_name
        self.files = files


class AnnouncementPage:
    def __init__(self, page_url: str, default_url: str):
        self.page_url = page_url
        self.default_url = default_url


def clean_title(title):
    return " ".join(title.split())


def filter_bmp_characters(text):
    return clean_text(text)


_board_deadline = ContextVar('board_response_deadline', default=None)


def _remaining_board_time():
    deadline = _board_deadline.get()
    remaining = deadline - time.monotonic() if deadline is not None else 60.0
    if remaining <= 0.05:
        raise requests.Timeout('Board response window expired')
    return remaining


def _get_board_response(url, *, isolated=False):
    for attempt in range(2):
        try:
            remaining = _remaining_board_time()
            connect = min(HTTP_TIMEOUT[0], remaining / 3)
            read = min(HTTP_TIMEOUT[1], remaining - connect)
            response = (public_http.get_fresh if isolated else http_get)(url, verify=False, timeout=(connect, read))
            if getattr(response, 'status_code', 200) in {408, 429, 500, 502, 503, 504}:
                # A transient school response follows the same retry/defer path.
                raise requests.ConnectionError('Temporary board response', response=response)
            response.raise_for_status()
            return response
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
            event(
                "수집",
                f"연결 지연, 잠시 후 다시 확인: {url}",
                source_url=url,
                console=False,
            )
            time.sleep(min(2, _remaining_board_time()))


def get_anns_url(announcementPage, n, prefetched=None):
    token = _board_deadline.set(time.monotonic() + 60)
    try:
        return _collect_anns_url(announcementPage, n, prefetched)
    except (requests.Timeout, requests.ConnectionError, FutureTimeout, TimeoutError):
        record_board_deferred()
        event('수집', f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} {announcementPage.number} | 응답 없음 · 다음 사이클 재확인: {announcementPage.page_url}", plain=True, outcome='response_deferred', source_url=announcementPage.page_url)
        return [], announcementPage.number
    finally:
        _board_deadline.reset(token)


def _school_unavailable_page(soup):
    text = soup.get_text(" ", strip=True)
    closed = ("메뉴이(가) 존재 하지 않습니다", "사용중지된 싱글 모듈입니다", "중지된 사이트입니다.",
              "it is homepage that became stop")
    return any(message in text for message in closed) or bool(
        soup.title and soup.title.get_text(strip=True) == "알림메세지"
        and "사이트이(가) 존재 하지 않습니다" in text
    )


def _collect_anns_url(announcementPage, n, prefetched=None):
    from together.crawler.onestop import menu_for, collect
    if menu_for(announcementPage.page_url):
        return collect(announcementPage, n, event, record_board_result)
    is_university = "CMS/Board/PopupBoard.do" in announcementPage.page_url
    try:
        # 기존 사이트와의 호환성을 위해 인증서 검증 설정을 유지한다.
        if prefetched is None:
            response = _get_board_response(announcementPage.page_url)
        else:
            try:
                response = prefetched.result(timeout=_remaining_board_time())
            except requests.exceptions.RequestException:
                # 사전조회 실패는 원래 순서에서 기존 재시도 경로로 처리한다.
                response = _get_board_response(announcementPage.page_url)
        soup = BeautifulSoup(response.text, "html.parser")
        from together.crawler.article_id_boards import configured_board, entries
        card_scope = configured_board(announcementPage.page_url)
        valid_card = card_scope and entries(soup, response.url, card_scope) is not None
        if (
            soup.find("tbody") is None
            and not valid_card
            and not _school_unavailable_page(soup)
        ):
            event("수집", "목록 형식 재확인", source_url=announcementPage.page_url, console=False)
            response = _get_board_response(announcementPage.page_url)
            soup = BeautifulSoup(response.text, "html.parser")
            if (
                soup.find('tbody') is None
                and not (card_scope and entries(soup, response.url, card_scope) is not None)
                and not _school_unavailable_page(soup)
            ):
                from together.crawler.response_evidence import preserve_missing_list
                try:
                    preserve_missing_list(BASE_DIR, announcementPage.page_url, response)
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    event('수집', '목록 응답 증거 저장 실패', error=type(exc).__name__, source_url=announcementPage.page_url, console=False)
                response = _get_board_response(announcementPage.page_url, isolated=True)
                soup = BeautifulSoup(response.text, 'html.parser')
                if soup.find('tbody') is None and not _school_unavailable_page(soup):
                    from together.crawler.list_recovery import recover_list
                    recovered = recover_list(announcementPage.page_url, soup, _get_board_response)
                    if recovered:
                        response, soup = recovered
                        event('수집', '직접 목록 조회로 복구', source_url=announcementPage.page_url, console=False)
    except (requests.Timeout, requests.ConnectionError, FutureTimeout, TimeoutError):
        record_board_deferred()
        event('수집', f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} {announcementPage.number} | 응답 없음 · 다음 사이클 재확인: {announcementPage.page_url}", plain=True, outcome='response_deferred', source_url=announcementPage.page_url)
        return [], announcementPage.number
    except requests.exceptions.RequestException as e:
        record_board_result(False)
        event(
            "수집",
            f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} | 요청 처리 실패: {type(e).__name__} - {announcementPage.page_url}",
            source_url=announcementPage.page_url,
            level="WARN",
            error=type(e).__name__,
        )
        return [], announcementPage.number

    if not is_university and soup.find("tbody") is None and _school_unavailable_page(soup):
        record_board_result(None)
        event("수집", f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} {announcementPage.number} | 학교 사이트에서 운영 중단: {announcementPage.page_url}", plain=True, outcome="source_unavailable", source_url=announcementPage.page_url)
        return [], announcementPage.number

    if "/CMS/Board/Board.do" in announcementPage.page_url:
        from together.crawler.auxiliary_cms import manager_for, collect
        if manager_for(announcementPage.page_url):
            return collect(announcementPage, soup, response.url, n, event, record_board_result)

    if not is_university:
        from together.crawler.article_id_boards import configured_board, collect
        expected = configured_board(announcementPage.page_url)
        if expected:
            from together.crawler.article_id_boards import entries

            # 갤러리형 게시판이 일시적으로 껍데기 HTML만 돌려주는 경우가 있어
            # 게시판 식별 폼과 글 링크가 함께 확인될 때까지 짧게 재조회한다.
            for _ in range(2):
                if entries(soup, response.url, expected) is not None:
                    break
                event(
                    "수집",
                    "목록 형식 재확인",
                    source_url=announcementPage.page_url,
                    console=False,
                )
                response = _get_board_response(announcementPage.page_url)
                soup = BeautifulSoup(response.text, "html.parser")
            if entries(soup, response.url, expected) is None:
                record_board_deferred()
                event('수집', f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} {announcementPage.number} | 목록 응답 없음 · 다음 사이클 재확인: {announcementPage.page_url}", plain=True, outcome='response_deferred', source_url=announcementPage.page_url)
                return [], announcementPage.number
            selected, maximum = collect(announcementPage, soup, response.url, expected, n, event, record_board_result)
            if selected:
                from .detail_recovery import listing
                announcementPage.detail_rows = listing(soup,response.url)
            return selected, maximum

    # 정적 HTML은 한 번만 받아 파싱한다.
    table_element = soup.find("tbody")
    if table_element is None:
        record_board_deferred()
        event('수집', f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} {announcementPage.number} | 목록 응답 없음 · 다음 사이클 재확인: {announcementPage.page_url}", plain=True, outcome='response_deferred', source_url=announcementPage.page_url)
        return [], announcementPage.number
    record_board_result(True)

    if table_element:
        rows = table_element.find_all("tr")
    else:
        rows = []

    announcement_numbers = []
    urls = []

    # 새 공지의 링크가 없으면 저장된 공지 번호를 유지한다.
    for row in rows:
        number = row.select_one("td._artclTdNum, td.number, td.num, td.td-num")
        if (
            number
            and number.get_text(strip=True).isdigit()
            and int(number.get_text(strip=True)) > announcementPage.number
        ):
            link = row.select_one(
                "td._artclTdTitle a[href], td.subject a[href], td.td-title a[href]"
            )
            if link is None and row.select_one("td.number"):
                link = row.select_one("a[href]")
            if link is None or not link.get("href", "").strip():
                event(
                    "수집",
                    f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} | 공지 링크 누락; 번호 유지: {announcementPage.page_url}",
                    level="INFO",
                )
                return [], announcementPage.number

    for row in rows:
        try:
            # 일반 학과 게시판
            number_tag = row.find("td", class_="_artclTdNum")
            number_text = number_tag.get_text(strip=True)
        except AttributeError:
            try:
                # 기계공학부 게시판
                number_tag = row.find("td", class_="number")
                number_text = (
                    number_tag.get_text(strip=True).replace("<br>", "").strip()
                )
            except AttributeError:
                try:
                    # 대학 공지 게시판
                    number_tag = row.find("td", class_="num")
                    number_text = (
                        number_tag.get_text(strip=True).replace("<br>", "").strip()
                    )
                except AttributeError:
                    try:
                        # td-num 형식 게시판
                        number_tag = row.find("td", class_="td-num")
                        number_text = number_tag.get_text(strip=True)
                    except AttributeError:
                        continue

        if number_text.isdigit():
            announcement_numbers.append(int(number_text))

    if announcement_numbers:
        max_announcement_number = max(
            announcement_numbers, default=announcementPage.number
        )
        difference = max_announcement_number - announcementPage.number
        status = (f"💡{difference}개의 New Announcment!: " if difference > 0 else "새로 추가된 공지사항 없음: ")
        event("수집", f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} {max_announcement_number} | {status}{announcementPage.page_url}", plain=True)

        idx = 0
        num_idx = 0

        # 둘째 줄은 대학 공지의 마지막 확인 제목이다.
        with open("yesterday.txt", "r", encoding="utf-8") as file:
            lines = file.readlines()
        last_yesterday_title = lines[1].strip() if len(lines) >= 2 else None

        for row in rows:
            number_tag = row.find("td", class_="_artclTdNum")
            if number_tag is None or not number_tag.get_text(strip=True).isdigit():
                try:
                    number_tag = row.find("td", class_="number")
                    if (
                        number_tag is None
                        or not number_tag.get_text(strip=True)
                        .replace("<br>", "")
                        .strip()
                        .isdigit()
                    ):
                        try:
                            number_tag = row.find("td", class_="num")
                            if number_tag and number_tag.get_text(strip=True).isdigit():
                                announcement_number = int(
                                    number_tag.get_text(strip=True)
                                )
                                if announcement_number > announcementPage.number:
                                    title_tag = row.find("td", class_="subject")
                                    if title_tag:
                                        element = title_tag.find("a")
                                        if element:
                                            url = urljoin(response.url, element["href"])
                                            urls.append(url)

                            # 원본의 고정 공지 제목 기준과 한 번에 하나씩 확인하는 순서를 유지한다.
                            elif number_tag and number_tag.find("img"):
                                title_tag = row.find("td", class_="subject")
                                if title_tag:
                                    element = title_tag.find("a", href=True)
                                    if element:
                                        title = element.get_text(strip=True)
                                        if title == last_yesterday_title:
                                            idx += 1
                                        if idx == 0:
                                            url = urljoin(response.url, element["href"])
                                            if title in recent_title():
                                                while len(lines) < 2:
                                                    lines.append("\n")
                                                lines[1] = title + "\n"
                                                with open(
                                                    "yesterday.txt",
                                                    "w",
                                                    encoding="utf-8",
                                                ) as file:
                                                    file.writelines(lines)
                                                num_idx += 1
                                                event(
                                                    "고정 공지",
                                                    "중복 공지이므로 패스",
                                                    plain=True,
                                                )
                                            else:
                                                discovered = getattr(announcementPage, 'on_discovered', None)
                                                if discovered:
                                                    discovered(url)
                                                urls.append(url)
                                                idx += 1
                                                if num_idx == 0:
                                                    while len(lines) < 2:
                                                        lines.append("\n")
                                                    lines[1] = title + "\n"
                                                    with open(
                                                        "yesterday.txt",
                                                        "w",
                                                        encoding="utf-8",
                                                    ) as file:
                                                        file.writelines(lines)
                                                    num_idx += 1

                            # td-num 형식 게시판
                            else:
                                number_tag = row.find("td", class_="td-num")
                                if (
                                    number_tag
                                    and number_tag.get_text(strip=True).isdigit()
                                ):
                                    announcement_number = int(
                                        number_tag.get_text(strip=True)
                                    )
                                    if announcement_number > announcementPage.number:
                                        title_tag = row.find("td", class_="td-title")
                                        if title_tag:
                                            element = title_tag.find("a")
                                            if element:
                                                url = element["href"]
                                                urls.append(urljoin(response.url, url))

                        except AttributeError:
                            continue
                    else:
                        # 기계공학부의 goDetail 호출을 상세 주소로 변환한다.
                        announcement_number = int(
                            number_tag.get_text(strip=True).replace("<br>", "").strip()
                        )
                        if announcement_number > announcementPage.number:
                            element = row.find("a", href=True)
                            if element:
                                href_value = element["href"]
                                if href_value.startswith("javascript:goDetail("):
                                    detail_id = (
                                        href_value.split("(")[1]
                                        .split(")")[0]
                                        .strip("'\" ")
                                    )
                                    if not detail_id.isdigit():
                                        continue

                                    url = None

                                    if "sub01_01.php" in announcementPage.page_url:
                                        url = f"{announcementPage.page_url.split('?')[0]}?seq={detail_id}&db=hakbunotice&page=1&perPage=20&SearchPart=BD_SUBJECT&SearchStr=&page_mode=view"
                                    elif "sub01_02.php" in announcementPage.page_url:
                                        url = f"{announcementPage.page_url.split('?')[0]}?seq={detail_id}&db=gradnotice&page=1&perPage=20&SearchPart=BD_SUBJECT&SearchStr=&page_mode=view"
                                    elif "sub01_05.php" in announcementPage.page_url:
                                        url = f"{announcementPage.page_url.split('?')[0]}?seq={detail_id}&db=supervision&page=1&perPage=20&SearchPart=BD_SUBJECT&SearchStr=&page_mode=view"

                                    if url:
                                        urls.append(url)
                except AttributeError:
                    continue
            else:
                # 일반 학과 게시판
                announcement_number = int(number_tag.get_text(strip=True))
                if announcement_number > announcementPage.number:
                    title_tag = row.find("td", class_="_artclTdTitle")
                    if title_tag:
                        element = title_tag.find("a", class_="artclLinkView")
                        if element:
                            url = element["href"]
                            urls.append(urljoin(response.url, url))
        # 상세 링크 추출에 실패하면 공지 번호를 넘기지 않는다.
        urls = list(dict.fromkeys(urls))
        if any(urlparse(url).scheme not in ("http", "https") for url in urls):
            raise ValueError(f"Invalid notice link: {announcementPage.page_url}")
        if (
            max_announcement_number > announcementPage.number
            and not urls
            and not is_university
        ):
            event(
                "수집",
                f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} | 공지 링크 추출 실패; 번호 유지: {announcementPage.page_url}",
                level="WARN",
            )
            return [], announcementPage.number
        event(
            "게시판",
            f"처리 대상 {len(urls)}건 (미완료 이력 포함)",
            count=len(urls),
            source_url=announcementPage.page_url,
            console=False,
        )
        if urls:
            from .detail_recovery import listing
            announcementPage.detail_rows = listing(soup,response.url)
        return urls[::-1], max_announcement_number
    elif (
        not is_university
        and table_element is not None
        and soup.select_one("th._artclThNum, th.th-num")
        and any(
            message in table_element.get_text(" ", strip=True)
            for message in ("게시물이(가) 없습니다", "there is no a posting")
        )
    ):
        event("수집", f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} {announcementPage.number} | 새로 추가된 공지사항 없음: {announcementPage.page_url}", plain=True)
        return [], announcementPage.number
    else:
        event(
            "수집",
            f"{n}. {getattr(announcementPage, 'display_name', announcementPage.department)} | 공지사항을 찾을 수 없습니다 : {announcementPage.page_url}",
            level="WARN",
        )
        return [], announcementPage.number


def response_unavailable(exc):
    return isinstance(exc, (requests.Timeout, requests.ConnectionError, TimeoutError, urllib3.exceptions.TimeoutError)) or (
        isinstance(exc, requests.HTTPError)
        and getattr(getattr(exc, 'response', None), 'status_code', None) in {408, 429, 500, 502, 503, 504}
    )


def crawl_ann_partial(url: str, *, source_response=None) -> Announcement:
    from together.crawler.onestop import menu_for, client
    if menu_for(url):
        return client().article(url)
    try:
        response = source_response if source_response is not None else http_get(url, verify=False, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        from .detail_recovery import remember_limit
        remember_limit(url,getattr(e,'response',None))
        event(
            "수집",
            "원문 응답 없음 · 다음 사이클 재확인" if response_unavailable(e) else f"요청 처리 실패: {type(e).__name__}",
            level="INFO" if response_unavailable(e) else "WARN",
            error=type(e).__name__,
        )
        return None

    from .detail_recovery import identity
    actual = getattr(response, 'url', None)
    if isinstance(actual,str) and identity(url) and identity(actual) and identity(actual)!=identity(url):
        return None
    soup = BeautifulSoup(response.text, "html.parser")

    # 일반 학과, 기계공학부, 신규 양식 순으로 제목을 찾는다.
    title_element = soup.find("h2", class_="artclViewTitle")
    if not title_element:
        title_element = soup.find("h4", class_="vtitle")
    if not title_element:
        dt_elements = soup.find_all("dt")
        for dt in dt_elements:
            if "제목" in dt.get_text():
                title_element = dt.find_next_sibling("dd")
                break
    if not title_element:
        title_div = soup.find("div", class_="title")
        if title_div:
            title_element = title_div.find("strong")

    title = (
        filter_bmp_characters(clean_title(title_element.get_text(strip=True)))
        if title_element
        else "제목 없음"
    )

    # 게시판 양식에 맞는 본문 영역을 찾는다.
    content_text_element = soup.find("div", class_="artclView")
    if not content_text_element:
        content_text_element = soup.find("div", id="boardContents")
    if not content_text_element:
        content_text_element = soup.find("div", class_="board-contents clear")
    if not content_text_element:
        content_text_element = soup.find("div", class_="txt")

    if title_element is None or content_text_element is None:
        from together.notices.intelligence.collection import preserve_unknown_article
        preserve_unknown_article(soup, response.url, BASE_DIR)

    content_text = (
        filter_bmp_characters(content_text_element.get_text(strip=True))
        if content_text_element
        else "내용 없음"
    )

    return Announcement(
        title=title,
        url=url,
        notice_board_name="",
        content_html=str(content_text_element) if content_text_element else "",
        content_text=content_text,
        files=[],
        metadata=extract_metadata(soup, response.url, requested_url=url),
    )


def crawl_ann(url: str, category: str, *, source_response=None) -> Announcement:
    from together.crawler.onestop import menu_for, client
    if menu_for(url):
        return client().article(url, category)
    try:
        response = source_response if source_response is not None else http_get(url, verify=False, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        event(
            "수집",
            "원문 응답 없음 · 다음 사이클 재확인" if response_unavailable(e) else f"요청 처리 실패: {type(e).__name__}",
            level="INFO" if response_unavailable(e) else "WARN",
            error=type(e).__name__,
        )
        return None

    from .detail_recovery import identity
    actual = getattr(response, 'url', None)
    if isinstance(actual,str) and identity(url) and identity(actual) and identity(actual)!=identity(url):
        return None
    soup = BeautifulSoup(response.text, "html.parser")
    base_url = response.url

    title_element = soup.find("h2", class_="artclViewTitle")
    if not title_element:
        title_element = soup.find("h4", class_="vtitle")
    if not title_element:
        dt_elements = soup.find_all("dt")
        for dt in dt_elements:
            if "제목" in dt.get_text():
                title_element = dt.find_next_sibling("dd")
                break
    if not title_element:
        title_div = soup.find("div", class_="title")
        if title_div:
            title_element = title_div.find("strong")

    title = (
        filter_bmp_characters(clean_title(title_element.get_text(strip=True)))
        if title_element
        else "제목 없음"
    )

    content_text_element = soup.find("div", class_="artclView")
    if not content_text_element:
        content_text_element = soup.find("div", id="boardContents")
    if not content_text_element:
        content_text_element = soup.find("div", class_="board-contents clear")
    if not content_text_element:
        content_text_element = soup.find("div", class_="txt")

    if content_text_element:
        for img_tag in content_text_element.find_all("img"):
            img_url = img_tag.get("src")
            if img_url:
                full_img_url = urljoin(base_url, img_url.replace("\\", "/"))
                img_tag["src"] = full_img_url
        content_html = filter_bmp_characters(str(content_text_element))
        content_text = filter_bmp_characters(content_text_element.get_text(strip=True))
    else:
        content_html = ""
        content_text = "내용 없음"

    files = []
    if category != "해당없음":
        os.makedirs("downloads", exist_ok=True)

        def download_file(file_url, file_name):
            full_file_url = urljoin(base_url, file_url)
            try:
                result = download_attachment(full_file_url, file_name, referer=base_url)
                if result is None:
                    return
                if result["path"] not in files:
                    files.append(result["path"])
                event(
                    "첨부",
                    f"파일 다운로드 완료: {result['filename']}",
                    plain=True,
                    source_url=full_file_url,
                    filename=result["filename"],
                    bytes=result["bytes"],
                    sha256=result["sha256"],
                )
            except Exception as exc:
                event(
                    "첨부",
                    f"다운로드 실패: {file_name or '(이름 없음)'} / {type(exc).__name__}",
                    level="ERROR",
                    source_url=full_file_url,
                    filename=file_name,
                    error=type(exc).__name__,
                )

        # 일반 학과 첨부파일
        for insert in soup.find_all("dd", class_="artclInsert"):
            for li in insert.find_all("li"):
                link_tag = li.find("a")
                if link_tag and "download.do" in link_tag["href"]:
                    file_url = link_tag["href"]
                    file_name = sanitize_filename(link_tag.get_text(strip=True))
                    download_file(file_url, file_name)

        # 대학 공지 첨부파일
        for li in soup.select(
            "div.board-view-winfo div.board-winfo-files ul.board-view-filelist li"
        ):
            link_tag = li.find("a")
            if link_tag and "downloadRun.do" in link_tag["href"]:
                file_url = link_tag["href"]
                file_name = sanitize_filename(link_tag.get_text(strip=True))
                download_file(file_url, file_name)

        # 기계공학부 첨부파일
        for link_tag in soup.select("dl.half-box01 a.add-file"):
            if link_tag and (
                "download.asp" in link_tag["href"] or "download.php" in link_tag["href"]
            ):
                file_url = link_tag["href"]
                raw_text = link_tag.get_text(strip=True)
                file_name_text = (
                    raw_text.rsplit(" (", 1)[0] if " (" in raw_text else raw_text
                )
                file_name = sanitize_filename(file_name_text.strip())
                download_file(file_url, file_name)
        # 신규 양식 첨부파일
        for li in soup.select("div.attachment ul li"):
            link_tag = li.find("a", href=True)
            # 미리보기 링크는 다운로드에서 제외한다.
            if (
                link_tag
                and "download.do" in link_tag["href"]
                and not link_tag.has_attr("class")
            ):
                file_url = link_tag["href"]
                file_name = sanitize_filename(link_tag.get_text(strip=True))
                download_file(file_url, file_name)

    return Announcement(
        title=title,
        url=url,
        notice_board_name="",
        content_html=content_html,
        content_text=content_text,
        files=files,
        metadata=extract_metadata(soup, response.url, requested_url=url),
    )
