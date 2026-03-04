"""
ハッシュハット YouTube Analytics データ取得スクリプト
毎日GitHub Actionsから自動実行されます
"""
import os
import json
import pickle
from datetime import datetime
from collections import defaultdict

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    'https://www.googleapis.com/auth/yt-analytics.readonly',
    'https://www.googleapis.com/auth/youtube.readonly'
]
CHANNEL_ID = 'UC8ooGb1abHlDfnt3Jg8GKXQ'
START_DATE = '2023-12-01'

def get_credentials():
    """認証情報を取得（初回のみブラウザ認証が必要）"""
    creds = None

    # GitHub Actions環境: 環境変数からトークン読み込み
    token_json = os.environ.get('YOUTUBE_TOKEN_JSON')
    if token_json:
        creds = Credentials.from_authorized_user_info(json.loads(token_json), SCOPES)

    # ローカル環境: token.jsonから読み込み
    elif os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)

    # トークンが無効・期限切れの場合リフレッシュ
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())

    # 初回認証（ローカルのみ）
    if not creds or not creds.valid:
        if not os.path.exists('client_secret.json'):
            raise FileNotFoundError('client_secret.json が見つかりません。手順書を確認してください。')
        flow = InstalledAppFlow.from_client_secrets_file('client_secret.json', SCOPES)
        creds = flow.run_local_server(port=0)
        # token.json として保存
        with open('token.json', 'w') as f:
            f.write(creds.to_json())
        print('✅ token.json を保存しました（GitHubのSecretsに登録してください）')

    return creds


def categorize(title, length_sec):
    """動画を種別分類"""
    try:
        l = int(length_sec)
    except:
        return 'short'
    if l <= 60:
        return 'short'
    keywords = ['配信', 'ライブ', 'ASMR', 'ライブカメラ', 'Live']
    if l > 3600 or any(k in title for k in keywords):
        return 'live'
    return 'long'


def fetch_data():
    print('🔄 YouTube Analytics データ取得開始...')
    creds = get_credentials()

    analytics = build('youtubeAnalytics', 'v2', credentials=creds)
    youtube = build('youtube', 'v3', credentials=creds)

    end_date = datetime.now().strftime('%Y-%m-%d')

    # --- 動画一覧取得（種別分類のため）---
    print('📋 動画リスト取得中...')
    video_categories = {}
    next_page = None
    while True:
        params = dict(
            part='snippet,contentDetails',
            forMine=True,
            type='video',
            maxResults=50,
            order='date'
        )
        if next_page:
            params['pageToken'] = next_page
        res = youtube.search().list(**params).execute()

        for item in res.get('items', []):
            vid_id = item['id'].get('videoId')
            if not vid_id:
                continue
            title = item['snippet'].get('title', '')
            # 動画の詳細（長さ）取得
            detail = youtube.videos().list(part='contentDetails', id=vid_id).execute()
            if detail['items']:
                duration = detail['items'][0]['contentDetails']['duration']
                # ISO8601 duration を秒に変換
                import re
                m = re.match(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', duration)
                if m:
                    h = int(m.group(1) or 0)
                    mi = int(m.group(2) or 0)
                    s = int(m.group(3) or 0)
                    total_sec = h*3600 + mi*60 + s
                else:
                    total_sec = 0
                video_categories[vid_id] = categorize(title, total_sec)

        next_page = res.get('nextPageToken')
        if not next_page:
            break

    print(f'  → {len(video_categories)}本の動画を分類しました')

    # --- 月別アナリティクス取得 ---
    print('📊 アナリティクスデータ取得中...')
    monthly = defaultdict(lambda: {
        'short': 0, 'long': 0, 'live': 0,
        'views': 0, 'watchTime': 0.0, 'subs': 0
    })

    # チャンネル全体の月別データ
    res = analytics.reports().query(
        ids=f'channel=={CHANNEL_ID}',
        startDate=START_DATE,
        endDate=end_date,
        metrics='views,estimatedMinutesWatched,subscribersGained',
        dimensions='month',
        sort='month'
    ).execute()

    for row in res.get('rows', []):
        month = row[0][:7]  # YYYY-MM
        monthly[month]['views'] = int(row[1])
        monthly[month]['watchTime'] = round(float(row[2]) / 60, 1)  # 分→時間
        monthly[month]['subs'] = int(row[3])

    # 動画別の公開月を取得して種別カウント
    res2 = analytics.reports().query(
        ids=f'channel=={CHANNEL_ID}',
        startDate=START_DATE,
        endDate=end_date,
        metrics='views',
        dimensions='video',
        sort='-views',
        maxResults=200
    ).execute()

    # 各動画の公開日を取得してカウント
    vid_ids_analytics = [row[0] for row in res2.get('rows', [])]
    for i in range(0, len(vid_ids_analytics), 50):
        batch = ','.join(vid_ids_analytics[i:i+50])
        detail = youtube.videos().list(part='snippet,contentDetails', id=batch).execute()
        for item in detail.get('items', []):
            vid_id = item['id']
            pub = item['snippet']['publishedAt'][:7]  # YYYY-MM
            title = item['snippet'].get('title', '')
            duration = item['contentDetails']['duration']
            import re
            m = re.match(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', duration)
            total_sec = 0
            if m:
                total_sec = int(m.group(1) or 0)*3600 + int(m.group(2) or 0)*60 + int(m.group(3) or 0)
            cat = categorize(title, total_sec)
            monthly[pub][cat] += 1

    # --- data.json に出力 ---
    sorted_months = sorted(monthly.keys())
    output = {
        'updated': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'months': sorted_months,
        'short':    [monthly[m]['short'] for m in sorted_months],
        'long':     [monthly[m]['long'] for m in sorted_months],
        'live':     [monthly[m]['live'] for m in sorted_months],
        'watchTime':[monthly[m]['watchTime'] for m in sorted_months],
        'subscribers': [monthly[m]['subs'] for m in sorted_months],
        'views':    [monthly[m]['views'] for m in sorted_months],
    }

    with open('data.json', 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f'✅ data.json を更新しました（{len(sorted_months)}ヶ月分）')
    print(f'   最終月: {sorted_months[-1]}')


if __name__ == '__main__':
    fetch_data()
