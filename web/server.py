#!/usr/bin/env python3
# [2-1] 하나 AI 학원 웹 서버 (FastAPI)

import os
import sys
import json
import re
import socket
import webbrowser
import time
import asyncio
import hmac      # [2-1] 비밀번호 비교 (시간 차이로 새지 않게)
import secrets   # [2-1] 로그인 표시(토큰) 만들기
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv

# [3-1] 프로젝트 루트를 경로에 추가 (hanabot 패키지 임포트용)
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
# [3-1] 하나봇 RAG 임포트
from hanabot.rag import answer_question, get_vector_store
# [3-3] 웹 서비스 임포트
from web.services import create_consult, reserve_gpu, calc_fee, enroll, calc_subject_fee   # [2-1] 과목당 수강료

# .env 로드
load_dotenv()

# 설정
PORT = int(os.getenv('WEB_PORT', 8080))
HOST = os.getenv('WEB_HOST', 'localhost')
PROJECT_ROOT = Path(__file__).parent.parent
WEB_STATIC = PROJECT_ROOT / 'web' / 'static'
RAG_PLAN = PROJECT_ROOT / 'data' / 'RAG_PLAN.md'
PAGES_MD = PROJECT_ROOT / 'web' / 'data' / 'pages.md'
# [2-1] 관리자 비밀번호 (.env 의 ADMIN_PASSWORD · 비어 있으면 관리자 로그인을 막음)
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', '')

# FastAPI 앱
app = FastAPI()

# [3-1] 스레드 풀 (RAG 질의용)
executor = ThreadPoolExecutor(max_workers=2)

# CORS 설정
app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)


# [2-1] 그림·CSS·JS를 바꾸면 모든 페이지에 바로 보이도록:
#       브라우저가 저장한 파일을 쓰기 전에 매번 "바뀌었나?"를 서버에 물어보게 함
@app.middleware('http')
async def no_stale_cache(request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith('/api'):
        response.headers['Cache-Control'] = 'no-cache'
    return response

# [2-1] RAG_PLAN.md 파싱
def parse_rag_docs():
    """RAG_PLAN.md에서 RAG_DOCS 부분을 파싱해서 JSON으로 반환"""
    if not RAG_PLAN.exists():
        return {}

    with open(RAG_PLAN, 'r', encoding='utf-8') as f:
        content = f.read()

    # RAG_DOCS_START와 RAG_DOCS_END 사이 추출
    start_marker = '<!-- RAG_DOCS_START -->'
    end_marker = '<!-- RAG_DOCS_END -->'

    start_idx = content.find(start_marker)
    end_idx = content.find(end_marker)

    if start_idx == -1 or end_idx == -1:
        return {}

    rag_content = content[start_idx + len(start_marker):end_idx]

    # # 제목, ## 소제목, 내용 파싱
    docs = {}
    current_title = None
    current_section = None
    current_text = []

    for line in rag_content.split('\n'):
        line = line.strip()

        if line.startswith('# ') and not line.startswith('## '):
            # 제목 (# 으로 시작, ## 아님)
            current_title = line[2:].strip()
            if current_title and current_title not in docs:
                docs[current_title] = {}
            current_section = None
            current_text = []

        elif line.startswith('## '):
            # 소제목
            if current_title:
                if current_section and current_text:
                    docs[current_title][current_section] = ' '.join(current_text).strip()

                current_section = line[3:].strip()
                current_text = []

        elif line and current_title and current_section:
            # 내용
            current_text.append(line)

    # 마지막 항목 저장
    if current_title and current_section and current_text:
        docs[current_title][current_section] = ' '.join(current_text).strip()

    return docs


# [3-2] 페이지 마크다운 파싱
def parse_pages():
    """web/data/pages.md에서 페이지 내용을 파싱해서 JSON으로 반환"""
    if not PAGES_MD.exists():
        return {}

    with open(PAGES_MD, 'r', encoding='utf-8') as f:
        content = f.read()

    # # 제목, ## 소제목, 내용 파싱 (RAG_PLAN과 동일)
    docs = {}
    current_title = None
    current_section = None
    current_text = []

    for line in content.split('\n'):
        line = line.rstrip()

        if line.startswith('# ') and not line.startswith('## '):
            # 제목 (# 으로 시작, ## 아님)
            current_title = line[2:].strip()
            if current_title and current_title not in docs:
                docs[current_title] = {}
            current_section = None
            current_text = []

        elif line.startswith('## '):
            # 소제목
            if current_title:
                if current_section and current_text:
                    docs[current_title][current_section] = '\n'.join(current_text).strip()

                current_section = line[3:].strip()
                current_text = []

        elif line and current_title and current_section:
            # 내용
            current_text.append(line)

    # 마지막 항목 저장
    if current_title and current_section and current_text:
        docs[current_title][current_section] = '\n'.join(current_text).strip()

    return docs


# 캐시된 문서
_rag_docs_cache = None
_pages_cache = None

def get_rag_docs():
    """RAG 문서 캐시 (매번 파일 읽지 않기 위해)"""
    global _rag_docs_cache
    _rag_docs_cache = parse_rag_docs()
    return _rag_docs_cache


def get_pages():
    """페이지 문서 캐시"""
    global _pages_cache
    _pages_cache = parse_pages()
    return _pages_cache


# [2-1] API 엔드포인트
@app.get('/api/docs')
async def api_docs():
    """RAG_PLAN.md를 JSON으로 반환"""
    docs = get_rag_docs()
    return JSONResponse(docs)


# [3-2] 페이지 API (규정 아닌 안내 페이지)
@app.get('/api/pages')
async def api_pages():
    """web/data/pages.md를 JSON으로 반환"""
    pages = get_pages()
    return JSONResponse(pages)


# [3-3] 월별 시간표 API
@app.get('/api/schedule')
async def api_schedule(month: str = ''):
    """data/schedule/YYYY-MM.md를 표 데이터(JSON)로 반환"""
    if not month:
        # 기본값: 현재 월 (YYYY-MM 형식)
        from datetime import datetime
        month = datetime.now().strftime('%Y-%m')

    schedule_file = PROJECT_ROOT / 'data' / 'schedule' / f'{month}.md'

    if not schedule_file.exists():
        return JSONResponse({'exists': False, 'month': month})

    # Markdown 테이블 파싱
    try:
        with open(schedule_file, 'r', encoding='utf-8') as f:
            content = f.read()

        # 테이블 추출 (| 로 시작하는 줄들)
        lines = content.split('\n')
        table_data = []
        in_table = False

        for line in lines:
            if line.startswith('|'):
                # 헤더나 구분선 제외
                if '---' not in line:
                    # 헤더 행 제외 (첫 번째 |)
                    if not in_table or in_table:
                        cells = [cell.strip() for cell in line.split('|')[1:-1]]
                        # 헤더 행 (3개 이상 셀이고 "날짜" 포함) 제외
                        if cells and cells[0] != '날짜':
                            if len(cells) >= 6:
                                table_data.append({
                                    'date': cells[0],
                                    'day': cells[1],
                                    'course': cells[2],
                                    'morning': cells[3],
                                    'afternoon': cells[4],
                                    'note': cells[5] if len(cells) > 5 else ''
                                })
                        in_table = True

        return JSONResponse({
            'exists': True,
            'month': month,
            'schedule': table_data
        })
    except Exception as e:
        return JSONResponse({'exists': False, 'month': month, 'error': str(e)})


@app.get('/api/docs/{title}')
async def api_docs_title(title: str):
    """특정 제목의 모든 소제목 반환"""
    docs = get_rag_docs()
    if title in docs:
        return JSONResponse({title: docs[title]})
    return JSONResponse({}, status_code=404)


@app.get('/api/docs/{title}/{section}')
async def api_docs_section(title: str, section: str):
    """특정 제목의 소제목 내용 반환"""
    docs = get_rag_docs()

    # URL 디코딩 (한글 처리)
    section = section.replace('%20', ' ')

    if title in docs and section in docs[title]:
        return JSONResponse({
            'title': title,
            'section': section,
            'content': docs[title][section]
        })
    return JSONResponse({}, status_code=404)


# [3-1] 인사말 감지 및 처리
def is_greeting(message: str) -> tuple[bool, str]:
    """
    인사말을 감지하고, 맞으면 (True, 답변)을 반환
    그 외는 (False, '')을 반환
    """
    msg_lower = message.lower().strip()

    # 인사말 패턴 (소문자로 비교)
    greetings = {
        'hi': '안녕하세요! 하나 AI 학원 규정을 물어보세요. 예: 지각 몇 번이면 결석이야?',
        'hello': '안녕하세요! 하나 AI 학원 규정을 물어보세요. 예: 지각 몇 번이면 결석이야?',
        '안녕': '안녕하세요! 하나 AI 학원 규정을 물어보세요. 예: 지각 몇 번이면 결석이야?',
        '안녕하세요': '안녕하세요! 하나 AI 학원 규정을 물어보세요. 예: 지각 몇 번이면 결석이야?',
        '고마워': '도움이 되었다니 기뻐요! 더 궁금한 규정이 있으면 물어봐요 😊',
        '감사합니다': '도움이 되었다니 기뻐요! 더 궁금한 규정이 있으면 물어봐요 😊',
        '감사해': '도움이 되었다니 기뻐요! 더 궁금한 규정이 있으면 물어봐요 😊',
        '고마워요': '도움이 되었다니 기뻐요! 더 궁금한 규정이 있으면 물어봐요 😊',
    }

    for greeting_key, response in greetings.items():
        if msg_lower == greeting_key or msg_lower.startswith(greeting_key + ' ') or msg_lower.endswith(' ' + greeting_key):
            return True, response

    return False, ''


# [3-1] 채팅 엔드포인트 (하나봇 RAG 연결)
@app.post('/chat')
async def chat(request_body: dict):
    """사용자 메시지를 받고 RAG로 응답 반환"""
    message = request_body.get('message', '')

    # [3-1] 인사말 감지 (RAG 호출 없음)
    is_greet, greet_reply = is_greeting(message)
    if is_greet:
        return {'reply': greet_reply, 'sources': []}

    # [3-1] 스레드에서 RAG 질의 (서버 블로킹 방지)
    loop = asyncio.get_event_loop()
    reply, sources = await loop.run_in_executor(executor, answer_question, message)

    return {'reply': reply, 'sources': sources}


# [3-3] 상담 신청 엔드포인트
@app.post('/api/consult')
async def api_consult(request_body: dict):
    """상담 신청을 받고 저장"""
    student_id = request_body.get('student_id', '')
    course = request_body.get('course', '')
    desired_time = request_body.get('desired_time', '')
    inquiry = request_body.get('inquiry', '')

    result = create_consult(student_id, course, desired_time, inquiry)
    return JSONResponse(result)


# [3-4] GPU PC 예약 엔드포인트
@app.post('/api/reserve')
async def api_reserve(request_body: dict):
    """GPU PC 예약을 받고 저장"""
    student_id = request_body.get('student_id', '')
    date = request_body.get('date', '')
    start_time = request_body.get('start_time', '')
    duration = request_body.get('duration', 0)
    pc_number = request_body.get('pc_number', 0)

    result = reserve_gpu(student_id, date, start_time, duration, pc_number)
    return JSONResponse(result)


# [3-4] GPU PC 예약 현황 조회
@app.get('/api/reserve')
async def api_reserve_list(date: str = ''):
    """특정 날짜의 GPU PC 예약 현황 조회"""
    reserves_file = PROJECT_ROOT / 'web' / 'data' / 'reserves.json'

    if not reserves_file.exists():
        return JSONResponse({'date': date, 'reserves': []})

    try:
        with open(reserves_file, 'r', encoding='utf-8') as f:
            all_reserves = json.load(f)
    except json.JSONDecodeError:
        return JSONResponse({'date': date, 'reserves': []})

    # 지정된 날짜의 예약만 필터링
    if date:
        filtered_reserves = [r for r in all_reserves if r['date'] == date]
    else:
        filtered_reserves = all_reserves

    # [2-1] 누구나 보는 현황이라 학번 · 예약 번호는 빼고 자리(PC · 시각)만 돌려줌
    #       (전체 내용은 관리자용 /api/reserves 에서만)
    keep = ('date', 'pc_number', 'start_hour', 'start_time', 'duration')
    public_reserves = [{k: r.get(k) for k in keep} for r in filtered_reserves]

    return JSONResponse({'date': date, 'reserves': public_reserves})


# [3-5] 수강료 계산 엔드포인트
@app.post('/api/fee')
async def api_fee(request_body: dict):
    """수강료를 계산 (저장하지 않음)"""
    course = request_body.get('course', '')
    months = request_body.get('months', 0)
    discount_type = request_body.get('discount_type', '없음')

    result = calc_fee(course, months, discount_type)
    return JSONResponse(result)


# [3-5] 수강 신청 엔드포인트
@app.post('/api/enroll')
async def api_enroll(request_body: dict):
    """수강을 신청하고 저장"""
    student_id = request_body.get('student_id', '')
    course = request_body.get('course', '')
    months = request_body.get('months', 0)
    discount_type = request_body.get('discount_type', '없음')
    subjects = request_body.get('subjects')   # [2-1] 고른 과목 (있으면 과목당 10만 원)
    if subjects is not None and not isinstance(subjects, list):
        subjects = []

    result = enroll(student_id, course, months, discount_type, subjects=subjects)
    return JSONResponse(result)


# [2-1] 관리자 로그인 (비밀번호 하나 · 맞으면 로그인 쿠키를 줌 · 서버를 다시 켜면 다시 로그인)
ADMIN_COOKIE = 'hana_admin'
admin_tokens = set()   # 로그인한 브라우저의 표시(토큰) 모음 (메모리에만 보관)


def is_admin(request: Request) -> bool:
    """요청에 올바른 관리자 쿠키가 있는지 확인"""
    return request.cookies.get(ADMIN_COOKIE) in admin_tokens


async def read_json(request: Request) -> dict:
    """요청 본문(JSON) 읽기 · 깨진 글자나 잘못된 형식이면 빈 값"""
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def need_admin():
    """관리자가 아닐 때 돌려주는 응답"""
    return JSONResponse({'ok': False, 'message': '관리자 로그인이 필요해요.'}, status_code=401)


@app.post('/api/admin/login')
async def api_admin_login(request: Request):
    """관리자 비밀번호 확인 → 맞으면 로그인 쿠키"""
    if not ADMIN_PASSWORD:
        return JSONResponse({'ok': False, 'message': '관리자 비밀번호가 아직 정해지지 않았어요. .env 에 ADMIN_PASSWORD 를 넣어 주세요.'},
                            status_code=503)
    body = await read_json(request)
    password = str(body.get('password', ''))
    if not hmac.compare_digest(password.encode(), ADMIN_PASSWORD.encode()):
        await asyncio.sleep(0.5)   # 마구 넣어 보기를 느리게
        return JSONResponse({'ok': False, 'message': '비밀번호가 맞지 않아요. 다시 넣어 주세요.'}, status_code=401)
    token = secrets.token_urlsafe(32)
    admin_tokens.add(token)
    response = JSONResponse({'ok': True})
    response.set_cookie(ADMIN_COOKIE, token, httponly=True, samesite='lax', max_age=60 * 60 * 8)   # 8시간
    return response


@app.get('/api/admin/me')
async def api_admin_me(request: Request):
    """지금 관리자로 로그인되어 있는지"""
    return JSONResponse({'admin': is_admin(request), 'ready': bool(ADMIN_PASSWORD)})


@app.post('/api/admin/logout')
async def api_admin_logout(request: Request):
    """로그아웃: 토큰을 지우고 쿠키도 지움"""
    admin_tokens.discard(request.cookies.get(ADMIN_COOKIE))
    response = JSONResponse({'ok': True})
    response.delete_cookie(ADMIN_COOKIE)
    return response


# [2-1] 공지사항 (보기는 누구나 · 쓰기/삭제는 관리자만 · 저장은 web/data/notices.json)
NOTICES_FILE = PROJECT_ROOT / 'web' / 'data' / 'notices.json'
NOTICE_CATS = ('공지', '일정', '안내')
# 파일이 없을 때 처음 넣는 글 (예전 메인 화면에 적혀 있던 공지 3개)
NOTICE_SEED = [
    {'id': 3, 'cat': '공지', 'title': '11월 개강 안내', 'body': '11월 과정이 개강했어요. 자세한 일정은 시간표에서 확인해 주세요.',
     'date': '2026-11-18', 'pin': False, 'author': '하나 AI 학원'},
    {'id': 2, 'cat': '안내', 'title': 'GPU PC 점검 안내', 'body': '102 실습실 GPU PC 점검이 있어요. 점검 중에는 예약할 수 없어요.',
     'date': '2026-11-10', 'pin': False, 'author': '하나 AI 학원'},
    {'id': 1, 'cat': '일정', 'title': '수강 신청 개시', 'body': '기초반 · 실무반 수강 신청을 받아요. 홈페이지에서 가상 학번으로 신청해요.',
     'date': '2026-11-01', 'pin': False, 'author': '하나 AI 학원'},
]


def load_notices():
    """공지 목록 읽기 (파일이 없으면 처음 글 3개)"""
    if not NOTICES_FILE.exists():
        return [dict(n) for n in NOTICE_SEED]
    try:
        with open(NOTICES_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except json.JSONDecodeError:
        return []


def save_notices(notices):
    """공지 목록 저장"""
    NOTICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(NOTICES_FILE, 'w', encoding='utf-8') as f:
        json.dump(notices, f, ensure_ascii=False, indent=2)


def sort_notices(notices):
    """고정 글 먼저, 그다음 최신 글 먼저"""
    return sorted(notices, key=lambda n: (bool(n.get('pin')), n.get('date', ''), n.get('id', 0)), reverse=True)


@app.get('/api/notices')
async def api_notices():
    """공지 목록 (누구나)"""
    return JSONResponse({'notices': sort_notices(load_notices())})


@app.post('/api/notices')
async def api_notice_add(request: Request):
    """공지 쓰기 (관리자만)"""
    if not is_admin(request):
        return need_admin()
    body = await read_json(request)
    cat = str(body.get('cat', '공지'))
    title = str(body.get('title', '')).strip()
    text = str(body.get('body', '')).strip()
    if cat not in NOTICE_CATS:
        cat = '공지'
    if not title or not text:
        return JSONResponse({'ok': False, 'message': '제목과 내용을 써 주세요.'}, status_code=400)
    if len(title) > 60 or len(text) > 2000:
        return JSONResponse({'ok': False, 'message': '제목은 60자, 내용은 2000자까지 쓸 수 있어요.'}, status_code=400)

    from datetime import date
    notices = load_notices()
    notice = {
        'id': max([n.get('id', 0) for n in notices] + [0]) + 1,
        'cat': cat, 'title': title, 'body': text,
        'date': date.today().isoformat(),
        'pin': bool(body.get('pin')),
        'author': '하나 AI 학원',
    }
    notices.append(notice)
    save_notices(notices)
    return JSONResponse({'ok': True, 'notice': notice})


@app.delete('/api/notices/{notice_id}')
async def api_notice_delete(notice_id: int, request: Request):
    """공지 삭제 (관리자만)"""
    if not is_admin(request):
        return need_admin()
    notices = load_notices()
    left = [n for n in notices if n.get('id') != notice_id]
    if len(left) == len(notices):
        return JSONResponse({'ok': False, 'message': '그 공지를 찾지 못했어요.'}, status_code=404)
    save_notices(left)
    return JSONResponse({'ok': True})


# [2-1] 회원가입 (아이디 HANA-### 는 서버가 자동으로 · 이름 + 이메일이 같으면 같은 사람 · 저장은 web/data/members.json)
MEMBERS_FILE = PROJECT_ROOT / 'web' / 'data' / 'members.json'
MEMBER_ID_FILES = ('consults.json', 'enrolls.json', 'reserves.json')   # 예전 신청에 쓰인 학번과 겹치지 않게
EMAIL_RE = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
member_lock = asyncio.Lock()   # 두 사람이 동시에 가입해도 번호가 겹치지 않게


def load_members():
    """회원 목록 읽기 (없으면 빈 목록)"""
    if not MEMBERS_FILE.exists():
        return []
    try:
        with open(MEMBERS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except json.JSONDecodeError:
        return []


def next_member_id(members):
    """다음 아이디: 회원 · 예전 신청 기록에 쓰인 가장 큰 HANA 번호 + 1"""
    numbers = [int(m['member_id'][5:]) for m in members if str(m.get('member_id', '')).startswith('HANA-')]
    for name in MEMBER_ID_FILES:
        path = PROJECT_ROOT / 'web' / 'data' / name
        if path.exists():
            numbers += [int(n) for n in re.findall(r'HANA-(\d+)', path.read_text(encoding='utf-8'))]
    return f"HANA-{max(numbers + [0]) + 1:03d}"


@app.get('/api/members/next')
async def api_member_next():
    """새로 가입하면 받을 아이디 미리 보기 (번호만 알려 줌)"""
    return JSONResponse({'next_id': next_member_id(load_members())})


@app.post('/api/members')
async def api_member_join(request: Request):
    """회원가입: 같은 이름 + 같은 이메일이면 원래 아이디, 아니면 새 아이디"""
    body = await read_json(request)
    name = str(body.get('name', '')).strip()
    email = str(body.get('email', '')).strip()
    org = str(body.get('org', '')).strip()
    if not name or len(name) > 20:
        return JSONResponse({'ok': False, 'message': '이름을 20자 안으로 적어 주세요.'}, status_code=400)
    if not EMAIL_RE.match(email) or len(email) > 60:
        return JSONResponse({'ok': False, 'message': '이메일 모양을 확인해 주세요. (예: hana@example.com)'}, status_code=400)

    async with member_lock:
        members = load_members()
        # 같은 사람: 이름이 같고 이메일도 같음 (이메일은 대소문자 무시)
        same = next((m for m in members if m.get('name') == name and str(m.get('email', '')).lower() == email.lower()), None)
        if same:
            return JSONResponse({'ok': True, 'existed': True, 'member_id': same['member_id']})
        if not org or len(org) > 40:
            return JSONResponse({'ok': False, 'message': "학교 · 직장을 40자 안으로 적어 주세요. 없으면 '없음'이라고 적어요."}, status_code=400)
        from datetime import datetime
        member = {
            'member_id': next_member_id(members),
            'name': name, 'email': email, 'org': org,
            'joined_at': datetime.now().isoformat(timespec='seconds'),
        }
        members.append(member)
        MEMBERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(MEMBERS_FILE, 'w', encoding='utf-8') as f:
            json.dump(members, f, ensure_ascii=False, indent=2)
    return JSONResponse({'ok': True, 'existed': False, 'member_id': member['member_id']})


@app.get('/api/members')
async def api_member_list(request: Request):
    """회원 목록 (관리자만 · 이름 · 이메일이 들어 있어서)"""
    if not is_admin(request):
        return need_admin()
    return JSONResponse({'members': load_members()})


# [2-1] 회원 로그인 (아이디 + 이메일) · 내 성장 지도 (들은 횟수는 수강 신청 기록으로 셈)
MEMBER_COOKIE = 'hana_member'
member_tokens = {}   # 로그인 표시(토큰) → 회원 아이디 (메모리에만 · 서버를 다시 켜면 다시 로그인)
# 과목 9개 (RAG_PLAN 커리큘럼 순서) · 기초반 신청 1번 = 앞 5과목 1회씩, 실무반 신청 1번 = 뒤 4과목 1회씩
GROW_SUBJECTS = ['AI 기본 소양', '생성형 AI 활용', '프롬프트 엔지니어링', '바이브 코딩', '업무 자동화·ERP',
                 'Private LLM', 'AI 에이전트', '에이전틱 AI', 'AI 윤리와 보안']
COURSE_SUBJECTS = {'기초반': range(0, 5), '실무반': range(5, 9)}


def logged_member(request: Request):
    """로그인한 회원 (없으면 None)"""
    mid = member_tokens.get(request.cookies.get(MEMBER_COOKIE))
    return next((m for m in load_members() if m.get('member_id') == mid), None) if mid else None


@app.post('/api/member/login')
async def api_member_login(request: Request):
    """회원 로그인: 아이디와 이메일이 둘 다 맞으면 로그인 쿠키"""
    body = await read_json(request)
    mid = str(body.get('member_id', '')).strip().upper()
    email = str(body.get('email', '')).strip().lower()
    member = next((m for m in load_members() if m.get('member_id') == mid and str(m.get('email', '')).lower() == email), None)
    if not member:
        await asyncio.sleep(0.5)   # 마구 넣어 보기를 느리게
        return JSONResponse({'ok': False, 'message': '아이디와 이메일이 맞지 않아요. 다시 확인해 주세요.'}, status_code=401)
    token = secrets.token_urlsafe(32)
    member_tokens[token] = mid
    response = JSONResponse({'ok': True})
    response.set_cookie(MEMBER_COOKIE, token, httponly=True, samesite='lax', max_age=60 * 60 * 8)   # 8시간
    return response


@app.post('/api/member/logout')
async def api_member_logout(request: Request):
    member_tokens.pop(request.cookies.get(MEMBER_COOKIE), None)
    response = JSONResponse({'ok': True})
    response.delete_cookie(MEMBER_COOKIE)
    return response


@app.get('/api/member/me')
async def api_member_me(request: Request):
    """내 성장 지도 자료: 이름 · 과목별 들은 횟수 (로그인한 본인 것만)"""
    member = logged_member(request)
    if not member:
        return JSONResponse({'login': False})
    counts = [0] * len(GROW_SUBJECTS)
    for e in load_table('enroll'):
        if e.get('student_id') == member['member_id']:
            if e.get('subjects'):   # 과목을 골라 신청한 것: 고른 과목만 1회씩
                for name in e['subjects']:
                    if name in GROW_SUBJECTS:
                        counts[GROW_SUBJECTS.index(name)] += 1
            else:                   # 예전 신청(개월 수): 과정 전체 과목 1회씩
                for i in COURSE_SUBJECTS.get(e.get('course'), []):
                    counts[i] += 1
    return JSONResponse({'login': True, 'member_id': member['member_id'], 'name': member['name'],
                         'subjects': GROW_SUBJECTS, 'counts': counts})


# [2-1] 관리자: 상담 · 예약 · 수강 · 회원 고치기와 지우기 (추가는 하지 않음)
#   종류마다 저장 파일과 번호 칸 이름
ADMIN_TABLES = {
    'consult': ('consults.json', 'consult_id'),
    'reserve': ('reserves.json', 'reserve_id'),
    'enroll': ('enrolls.json', 'enroll_id'),
    'member': ('members.json', 'member_id'),
}
STUDENT_ID_RE = re.compile(r'^HANA-\d{3}$')
TIME_RE = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')
admin_edit_lock = member_lock   # 회원가입과 같은 자물쇠 (동시에 고치고 가입해도 안전하게)


def table_path(kind):
    return PROJECT_ROOT / 'web' / 'data' / ADMIN_TABLES[kind][0]


def load_table(kind):
    """목록 파일 읽기 (없거나 깨졌으면 빈 목록)"""
    path = table_path(kind)
    if not path.exists():
        return []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except json.JSONDecodeError:
        return []


def save_table(kind, rows):
    path = table_path(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


def check_edit(kind, row, body, rows):
    """고친 값 확인 → (바뀐 값 dict, 오류 문구). 오류가 있으면 아무것도 바꾸지 않음"""
    from datetime import date as _date
    s = lambda k: str(body.get(k, row.get(k, ''))).strip()
    new = {}
    if kind != 'member':
        sid = s('student_id').upper()
        if not STUDENT_ID_RE.match(sid):
            return None, '학번은 HANA-001 처럼 써 주세요.'
        new['student_id'] = sid

    if kind == 'consult':
        course, t, inquiry = s('course'), s('desired_time'), s('inquiry')
        if course not in ('기초반', '실무반', '모름'):
            return None, '관심 과정은 기초반 · 실무반 · 모름 중 하나예요.'
        if not TIME_RE.match(t) or not ('10:00' <= t <= '18:00'):
            return None, '희망 시간은 10:00 ~ 18:00 사이로 써 주세요.'
        if not inquiry or len(inquiry) > 1000:
            return None, '문의 내용을 1000자 안으로 써 주세요.'
        new.update(course=course, desired_time=t, inquiry=inquiry)

    elif kind == 'reserve':
        d, t = s('date'), s('start_time')
        try:
            duration, pc = int(body.get('duration', row.get('duration'))), int(body.get('pc_number', row.get('pc_number')))
            day = _date.fromisoformat(d)
        except (TypeError, ValueError):
            return None, '날짜 · 이용 시간 · PC 번호를 확인해 주세요.'
        if day.weekday() >= 5:
            return None, '평일(월~금)만 예약할 수 있어요.'
        if duration not in (2, 4) or pc not in (1, 2, 3, 4):
            return None, '이용 시간은 2 또는 4시간, PC는 1~4번이에요.'
        if not TIME_RE.match(t) or not t.endswith(':00'):
            return None, '시작 시각은 09:00 처럼 정시로 써 주세요.'
        start = int(t[:2])
        if start < 9 or start + duration > 21:
            return None, '예약은 09:00 ~ 21:00 사이에만 돼요.'
        # 같은 PC · 같은 날 다른 예약과 겹치는지 (자기 자신은 빼고)
        for r in rows:
            if r is row or r.get('pc_number') != pc or r.get('date') != d:
                continue
            if start < r['start_hour'] + r['duration'] and r['start_hour'] < start + duration:
                return None, f"GPU-{pc} 는 그 시간에 {r.get('reserve_id', '다른 예약')} 와 겹쳐요."
        new.update(date=d, start_time=t, start_hour=start, duration=duration, pc_number=pc)

    elif kind == 'enroll' and ('subjects' in body or row.get('subjects')):
        # [2-1] 과목을 골라 신청한 것: 과목 목록을 고치고 금액은 과목당 10만 원으로 다시 계산
        course, disc = s('course'), s('discount_type')
        subjects = body.get('subjects', row.get('subjects'))
        if disc not in ('없음', '재수강', '친구'):
            return None, '할인(없음 · 재수강 · 친구)을 확인해 주세요.'
        fee = calc_subject_fee(course, subjects if isinstance(subjects, list) else [], disc)
        if 'error' in fee:
            return None, fee['error']
        new.update(course=course, subjects=fee['subjects'], discount_type=disc, original_fee=fee['original_fee'],
                   discount_amount=fee['discount_amount'], final_fee=fee['final_fee'])

    elif kind == 'enroll':
        course, disc = s('course'), s('discount_type')
        try:
            months = int(body.get('months', row.get('months')))
        except (TypeError, ValueError):
            return None, '개월 수를 확인해 주세요.'
        if course not in ('기초반', '실무반') or not (1 <= months <= 12) or disc not in ('없음', '재수강', '친구'):
            return None, '과정 · 개월(1~12) · 할인(없음 · 재수강 · 친구)을 확인해 주세요.'
        fee = calc_fee(course, months, disc)   # 금액은 서버가 다시 계산
        new.update(course=course, months=months, discount_type=disc, original_fee=fee['original_fee'],
                   discount_amount=fee['discount_amount'], final_fee=fee['final_fee'])

    elif kind == 'member':
        name, email, org = s('name'), s('email'), s('org')
        if not name or len(name) > 20:
            return None, '이름을 20자 안으로 적어 주세요.'
        if not EMAIL_RE.match(email) or len(email) > 60:
            return None, '이메일 모양을 확인해 주세요.'
        if not org or len(org) > 40:
            return None, "학교 · 직장을 40자 안으로 적어 주세요. 없으면 '없음'."
        # 고친 뒤 다른 회원과 이름 + 이메일이 같아지면 같은 사람이 둘이 되므로 막음
        for m in rows:
            if m is not row and m.get('name') == name and str(m.get('email', '')).lower() == email.lower():
                return None, f"{m.get('member_id')} 와 이름 · 이메일이 같아져요. 다른 값으로 고쳐 주세요."
        new.update(name=name, email=email, org=org)
    return new, ''


@app.put('/api/admin/{kind}/{item_id}')
async def api_admin_edit(kind: str, item_id: str, request: Request):
    """관리자: 한 줄 고치기 (번호 · 신청일은 그대로)"""
    if not is_admin(request):
        return need_admin()
    if kind not in ADMIN_TABLES:
        return JSONResponse({'ok': False, 'message': '없는 목록이에요.'}, status_code=404)
    body = await read_json(request)
    key = ADMIN_TABLES[kind][1]
    async with admin_edit_lock:
        rows = load_table(kind)
        row = next((r for r in rows if str(r.get(key)) == item_id), None)
        if row is None:
            return JSONResponse({'ok': False, 'message': '그 항목을 찾지 못했어요.'}, status_code=404)
        new, err = check_edit(kind, row, body, rows)
        if err:
            return JSONResponse({'ok': False, 'message': err}, status_code=400)
        row.update(new)
        save_table(kind, rows)
    return JSONResponse({'ok': True, 'item': row})


@app.delete('/api/admin/{kind}/{item_id}')
async def api_admin_delete(kind: str, item_id: str, request: Request):
    """관리자: 한 줄 지우기"""
    if not is_admin(request):
        return need_admin()
    if kind not in ADMIN_TABLES:
        return JSONResponse({'ok': False, 'message': '없는 목록이에요.'}, status_code=404)
    key = ADMIN_TABLES[kind][1]
    async with admin_edit_lock:
        rows = load_table(kind)
        left = [r for r in rows if str(r.get(key)) != item_id]
        if len(left) == len(rows):
            return JSONResponse({'ok': False, 'message': '그 항목을 찾지 못했어요.'}, status_code=404)
        save_table(kind, left)
    return JSONResponse({'ok': True})


# [3-6] 관리자 화면용 API  ([2-1] 목록 보기는 관리자만)
@app.get('/api/consult')
async def api_consult_list(request: Request):
    """모든 상담 신청 조회"""
    if not is_admin(request):
        return need_admin()
    consults_file = PROJECT_ROOT / 'web' / 'data' / 'consults.json'

    if not consults_file.exists():
        return JSONResponse({'consults': []})

    try:
        with open(consults_file, 'r', encoding='utf-8') as f:
            consults = json.load(f)
    except json.JSONDecodeError:
        consults = []

    return JSONResponse({'consults': consults})


@app.get('/api/reserves')
async def api_reserves_list(request: Request):
    """모든 GPU PC 예약 조회"""
    if not is_admin(request):
        return need_admin()
    reserves_file = PROJECT_ROOT / 'web' / 'data' / 'reserves.json'

    if not reserves_file.exists():
        return JSONResponse({'reserves': []})

    try:
        with open(reserves_file, 'r', encoding='utf-8') as f:
            reserves = json.load(f)
    except json.JSONDecodeError:
        reserves = []

    return JSONResponse({'reserves': reserves})


@app.get('/api/enroll')
async def api_enroll_list(request: Request):
    """모든 수강 신청 조회"""
    if not is_admin(request):
        return need_admin()
    enrolls_file = PROJECT_ROOT / 'web' / 'data' / 'enrolls.json'

    if not enrolls_file.exists():
        return JSONResponse({'enrolls': []})

    try:
        with open(enrolls_file, 'r', encoding='utf-8') as f:
            enrolls = json.load(f)
    except json.JSONDecodeError:
        enrolls = []

    return JSONResponse({'enrolls': enrolls})


# [2-1] 정적 파일 제공
@app.get('/')
async def root():
    """메인 페이지"""
    return FileResponse(WEB_STATIC / 'index.html')


# [5-5] 에이전트 엔드포인트 (labs/5-5/hitl_graph 그래프 · interrupt 로 멈추고 버튼으로 이어가기)
sys.path.insert(0, str(PROJECT_ROOT / 'labs' / '5-5'))
sys.path.insert(0, str(PROJECT_ROOT / 'labs' / '4-4'))

try:
    from langgraph.types import Command
    from hitl_graph import create_hitl_graph, open_checkpointer, initial_state
    from guard_input import InputGuard

    # [5-5] 그래프는 한 번만 만들고 재사용 · 체크포인터는 파일(sqlite)에 저장
    agent_app = create_hitl_graph().compile(checkpointer=open_checkpointer())
    input_guard = InputGuard()
    AGENT_AVAILABLE = True
except Exception as e:
    AGENT_AVAILABLE = False
    print(f'⚠️ 에이전트 로드 실패: {e}')


def agent_reply(result: dict, thread_id: str, note: str = '') -> dict:
    """[5-5] 그래프 결과 → 화면 응답. 멈춤은 예외가 아니라 결과의 '__interrupt__' 로 알 수 있음"""
    if '__interrupt__' in result:
        card = result['__interrupt__'][0].value
        return {'status': 'approval_pending', 'thread_id': thread_id, 'note': note, **card}
    answer = result.get('final_answer') or '응답이 비어 있어요 (그래프가 답을 만들지 못함)'
    if note:
        answer = f'{note}\n\n{answer}'
    return {'status': 'completed', 'thread_id': thread_id, 'final_answer': answer}


@app.post('/api/agent')
async def api_agent(request_body: dict):
    """[5-5] 질문 → 입력 가드 → 팀 그래프 실행 (예약 · 취소면 승인 카드 정보로 멈춤)"""
    if not AGENT_AVAILABLE:
        return JSONResponse({'error': '에이전트 미지원'}, status_code=400)

    question = request_body.get('question', '').strip()
    student_id = request_body.get('student_id', 'HANA-001').strip().upper()
    if not question:
        return JSONResponse({'error': '질문 필수'}, status_code=400)

    # [5-5] 입력 가드 (4-4): 지시 무시 · 범위 밖 · 도구 악용은 차단, 개인정보는 가리고 진행
    question, passed, guard_msg = input_guard.guard(question)
    if not passed:
        return {'status': 'completed', 'thread_id': '', 'final_answer': f'🛡️ {guard_msg}'}

    thread_id = f'{student_id}-{int(time.time())}'
    config = {'configurable': {'thread_id': thread_id}}
    try:
        # [5-5] 모델 호출이 오래 걸리므로 스레드에서 실행 (그동안 다른 채팅이 멈추지 않게)
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            executor, lambda: agent_app.invoke(initial_state(question, student_id), config))
        return agent_reply(result, thread_id, guard_msg)
    except Exception as e:
        return JSONResponse({'error': str(e), 'thread_id': thread_id}, status_code=500)


@app.post('/api/agent/resume')
async def api_agent_resume(request_body: dict):
    """[5-5] [승인] y · [거절] n · [수정] 내용 → Command(resume=...) 로 같은 그래프를 이어서 실행"""
    if not AGENT_AVAILABLE:
        return JSONResponse({'error': '에이전트 미지원'}, status_code=400)

    thread_id = request_body.get('thread_id', '')
    response = str(request_body.get('response', '')).strip()
    if not thread_id or not response:
        return JSONResponse({'error': 'thread_id · response 필수'}, status_code=400)

    config = {'configurable': {'thread_id': thread_id}}
    if not agent_app.get_state(config).next:
        return {'status': 'completed', 'thread_id': thread_id, 'final_answer': '이미 끝난 요청이에요'}
    try:
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            executor, lambda: agent_app.invoke(Command(resume=response), config))
        return agent_reply(result, thread_id)    # 수정이면 다시 멈춰서 새 카드가 옴
    except Exception as e:
        return JSONResponse({'error': str(e), 'thread_id': thread_id}, status_code=500)


@app.get('/page.html')
async def page():
    """메뉴 페이지"""
    return FileResponse(WEB_STATIC / 'page.html')


# 정적 파일 마운트
app.mount('/', StaticFiles(directory=WEB_STATIC, html=True), name='static')


# [2-1] 포트 사용 여부 확인
def is_port_in_use(host, port):
    """포트가 이미 사용 중인지 확인"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((host, port)) == 0


# 실행
if __name__ == '__main__':
    import uvicorn

    # 포트 확인
    if is_port_in_use(HOST, PORT):
        print(f'\n⚠️ 이미 켜져 있어요. 브라우저에서 바로 여세요')
        print(f'📍 http://{HOST}:{PORT}\n')
        exit(0)

    print(f'\n🤖 하나 AI 학원 홈페이지를 엽니다')
    print(f'📍 http://{HOST}:{PORT}')
    print(f'💡 끄려면 Ctrl + C\n')

    # [3-1] 규정 문서 미리 로드 (첫 질문이 느리지 않게)
    print('📚 규정 문서를 준비 중...')
    try:
        get_vector_store()
        print('✅ 규정 문서 준비 완료\n')
    except Exception as e:
        print(f'⚠️ 규정 문서 로드 오류: {e}\n')

    # 서버 시작 후 브라우저 열기 (별도 스레드에서)
    def open_browser():
        time.sleep(3)  # 서버 시작 대기
        try:
            webbrowser.open(f'http://{HOST}:{PORT}')
        except Exception as e:
            print(f'⚠️ 브라우저 열기 실패: {e}')

    import threading
    browser_thread = threading.Thread(target=open_browser, daemon=True)
    browser_thread.start()

    # 서버 실행
    uvicorn.run(app, host=HOST, port=PORT, log_level='critical')
