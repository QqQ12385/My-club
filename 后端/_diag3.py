import sqlite3, json, time
c = sqlite3.connect("file:app/unified_msg.db?mode=ro", uri=True)
c.row_factory = sqlite3.Row
print("== apps ==")
for r in c.execute("SELECT key, connected, account, note FROM apps"):
    print(dict(r))
print("== contacts ==")
for r in c.execute("SELECT id, platform, name, chat FROM contacts ORDER BY platform, id"):
    print(dict(r))
print("== ha_events kinds ==")
for r in c.execute("SELECT kind, target, COUNT(*) n, MAX(ts) last FROM ha_events GROUP BY kind,target ORDER BY n DESC"):
    d=dict(r); d['last']=time.strftime('%m-%d %H:%M', time.localtime(d['last'])); print(d)
print("total events:", c.execute("SELECT COUNT(*) FROM ha_events").fetchone()[0])
print("== profile user platform messages convIds ==")
for r in c.execute("SELECT conv_id, sender, COUNT(*) n FROM messages WHERE platform='user' GROUP BY conv_id, sender ORDER BY n DESC LIMIT 12"):
    print(dict(r))
