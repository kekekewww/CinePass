"""Trial1445 模擬示範，唯讀。只輸出數字、時間、預定格式的座號與狀態。"""
import os, sys, re, sqlite3
from pathlib import Path
from contextlib import closing

PACKAGE = '5cb8846804584f7a7a080fe763f4f0aadc92ab89ccfdcf34e856440e1f15fa9a'
CATALOG = 'a035273805f095e25971cfbcd54aac07ff4c632c7d759aa781ec77b1dc853181'

def stop(msg):
    raise SystemExit("停止查詢｜" + msg)

def file_ok(p):
    return p.is_absolute() and p.resolve() == p and p.is_file() and p.stat().st_size > 0

def choose(mode):
    if mode == 'quick':
        root = Path.cwd()
        mark = root / 'local-trial1445' / '.trial1445'
        if not file_ok(mark) or mark.read_bytes() != PACKAGE.encode():
            stop('請從當次快啟的 Trial1445 目錄操作，找不到相符的快啟標記。')
        db = mark.parent / 'trial.sqlite3'
    elif mode == 'source':
        db = Path(os.environ.get('CINEPASS_DB', ''))
        if not db.is_absolute():
            stop('請明確指定本次原始碼版的 CINEPASS_DB 絕對路徑。')
    elif mode == 'docker':
        db = Path('/state/cinepass.sqlite3')
        if os.environ.get('CINEPASS_DB') != str(db):
            stop('容器路徑不符合 Trial1445。')
    else:
        stop('請指定 quick、source 或 docker。')
    if not file_ok(db):
        stop('資料庫不存在、為空或路徑含連結。請確認啟動方式與目錄。')
    return db

def main(mode, ids):
    if len(ids)>20 or len(set(ids))!=len(ids) or any(not re.fullmatch('[1-9][0-9]{0,17}',i) for i in ids):
        stop('請輸入 1 至 20 個不同的正整數訂單編號，勿輸入票碼。')
    path=choose(mode)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM import_logs WHERE status='success' AND digest=? LIMIT 1",(CATALOG,)).fetchone():
            stop('找不到本版模擬目錄的匯入紀錄，請確認資料來源。')
        if not ids:
            print("模式",mode,"｜SQLite",sqlite3.sqlite_version,"｜全庫快照")
            print("場次、最大訂單編號、訂單數、已付總額、成功付款總額、票數、核銷數")
            print(*db.execute("""SELECT (SELECT COUNT(*) FROM showtimes),COALESCE(MAX(id),0),COUNT(*),
                COALESCE(SUM(CASE WHEN status='paid' THEN total END),0),
                (SELECT COALESCE(SUM(amount),0) FROM payments WHERE status='success'),
                (SELECT COUNT(*) FROM tickets),(SELECT COUNT(redeemed_at) FROM tickets) FROM orders""").fetchone(),sep=' ｜ ')
            return
        lines=[]
        totals=[0]*7
        for ident in ids:
            row=db.execute("""SELECT o.showtime_id,o.status,o.total,datetime(o.created_at,'unixepoch','+8 hours'),
                   p.id IS NOT NULL, COALESCE(p.amount,0) FROM orders o
                   LEFT JOIN payments p ON p.order_id=o.id AND p.status='success' WHERE o.id=?""",(int(ident),)).fetchone()
            if not row:
                stop('指定訂單不存在，請核對當次資料庫與訂單編號。')
            show,status,total,created,paid,amount=row
            items=db.execute("""SELECT s.label, i.unit_price, t.id IS NOT NULL, t.redeemed_at IS NOT NULL
                  FROM order_items i JOIN seats s ON s.id=i.seat_id
                  LEFT JOIN tickets t ON t.item_id=i.id WHERE i.order_id=? ORDER BY s.label""",(int(ident),)).fetchall()
            if not items or any(not re.fullmatch('[A-Z][0-9]{1,3}',s[0]) for s in items) or status not in ('paid','held','expired','failed','cancelled'):
                stop('明細或狀態不符，請先私下查核。')
            if any(type(n)!=int for n in (show,total,amount,*(s[1] for s in items))):
                stop('金額或編號格式異常。')
            tickets,redeemed=[sum(s[k] for s in items) for k in (2,3)]
            lines.append(f"#{ident}　場 {show}　{created}　{status}　" + '、'.join(s[0] for s in items) +
                         f"　訂單 {total} 元　成功付款 {amount} 元　{tickets} 票　已核銷 {redeemed}")
            parts=(len(items),int(status=='paid'),total if status=='paid' else 0,paid,amount,tickets,redeemed)
            totals=[a+b for a,b in zip(totals,parts)]
        print("模式",mode,"｜僅指定訂單，時間為台灣下單時間")
        print(*lines,sep='\n')
        print('明細、已付單、已付總額、成功付款筆數、成功付款總額、票數、已核銷')
        print(*totals,sep=' ｜ ')

if __name__ == '__main__':
    try:
        main(sys.argv[1] if len(sys.argv)>1 else '',sys.argv[2:])
    except (sqlite3.Error,OSError,ValueError,TypeError,RuntimeError):
        stop('無法唯讀查詢。請私下核對檔案、權限、版本與資料完整性。')
