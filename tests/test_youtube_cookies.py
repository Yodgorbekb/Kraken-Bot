import asyncio, pytest
from app.services.youtube_cookies import *
class DB:
    d={}
    async def get_setting(s,k,v=""): return s.d.get(k,v)
    async def set_setting(s,k,v): s.d[k]=v
class S: bot_token="1:x"; session_vault_key=""; download_dir="/tmp"
RAW=b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tsecret123\n.evil.com\tTRUE\t/\tTRUE\t0\tSID\tz\n"
def test_youtube_cookie_roundtrip():
    async def go():
        m=YouTubeCookieManager(S(),DB())
        assert await m.save_cookie(RAW)==1
        assert "secret123" not in str(DB.d)
        async with m.cookiefile() as p: assert "secret123" in p.read_text()
        assert not p.exists()
        await m.delete_cookie()
        async with m.cookiefile() as p: assert p is None
    asyncio.run(go())
    with pytest.raises(YouTubeCookieError): parse_youtube_cookies(b"x")
