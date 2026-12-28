"""Test branch only: which websites of a topic can be read. The real crawler visits each for a while, at its normal speed. topic_look.py MINUTES"""
import statistics
import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent.parent)]
from llmserver import web_settings  # noqa: E402
from llmserver.web_crawler import CrawlerProcess  # noqa: E402
from llmserver.web_index import KNOWN, OUT, READ, WebIndex  # noqa: E402

WORK = """https://luatvietnam.vn/lao-dong-tien-luong/ https://luatvietnam.vn/bao-hiem/ https://luatvietnam.vn/thue-phi-le-phi/ https://thuvienphapluat.vn/hoi-dap-phap-luat/
https://thuvienphapluat.vn/chinh-sach-phap-luat-moi/ https://nhansu.vn/ https://luatminhkhue.vn/ https://luathoangphi.vn/ https://luatduonggia.vn/ https://ebh.vn/ https://ketoanthienung.net/
https://amis.misa.vn/ https://meinvoice.vn/tin-tuc/ https://einvoice.vn/tin-tuc/ https://baohiemxahoi.gov.vn/ https://baohiemxahoidientu.vn/ https://xaydungchinhsach.chinhphu.vn/
https://www.gdt.gov.vn/ https://accgroup.vn/ https://ketoanleanh.edu.vn/ https://ketoananpha.vn/ https://blog.topcv.vn/ https://www.vietnamworks.com/hrinsider/ https://jobsgo.vn/blog/ https://tanca.io/blog/
https://laodong.vn/bao-hiem/ https://nld.com.vn/lao-dong.htm https://laodongcongdoan.vn/ https://chinhsachonline.chinhphu.vn/ https://lawkey.vn/ https://luatquanghuy.vn/ https://hoatieu.vn/
https://webketoan.com/ https://thuedientu.gdt.gov.vn/ https://luatsux.vn/ https://lsx.vn/ https://bhxhtphcm.gov.vn/ https://vieclam24h.vn/nghe-nghiep/""".split()
CODE = """https://docs.python.org/3/ https://developer.mozilla.org/en-US/docs/Web/JavaScript/ https://developer.mozilla.org/en-US/docs/Web/CSS/ https://developer.mozilla.org/en-US/docs/Web/HTML/ https://nodejs.org/api/
https://react.dev/ https://www.typescriptlang.org/docs/ https://go.dev/doc/ https://doc.rust-lang.org/book/ https://learn.microsoft.com/en-us/sql/t-sql/ https://learn.microsoft.com/en-us/dotnet/csharp/
https://learn.microsoft.com/en-us/powershell/ https://www.sqlservertutorial.net/ https://www.sqlshack.com/ https://www.brentozar.com/ https://www.red-gate.com/simple-talk/ https://www.postgresql.org/docs/current/
https://www.sqlite.org/ https://dev.mysql.com/doc/refman/8.4/en/ https://redis.io/docs/ https://git-scm.com/ https://docs.github.com/en/ https://docs.docker.com/ https://kubernetes.io/docs/ https://nginx.org/en/docs/
https://www.w3schools.com/ https://www.geeksforgeeks.org/ https://www.tutorialspoint.com/ https://www.freecodecamp.org/news/ https://www.digitalocean.com/community/tutorials/ https://exceljet.net/
https://support.microsoft.com/en-us/office/ https://support.microsoft.com/en-us/ https://www.ablebits.com/ https://ss64.com/ https://www.cyberciti.biz/ https://man7.org/linux/man-pages/ https://phoenixnap.com/kb/ https://wiki.archlinux.org/
https://pandas.pydata.org/docs/ https://numpy.org/doc/stable/ https://fastapi.tiangolo.com/ https://flask.palletsprojects.com/ https://docs.djangoproject.com/en/ https://www.regular-expressions.info/ https://javascript.info/
https://css-tricks.com/ https://www.pythontutorial.net/ https://docs.npmjs.com/ https://www.baeldung.com/ https://www.atlassian.com/git/tutorials/ https://www.freeformatter.com/""".split()


MORE = """https://thuvienphapluat.vn/ https://thuvienphapluat.vn/phap-luat/ https://luatvietnam.vn/ https://baochinhphu.vn/ https://vbpl.vn/ https://congbao.chinhphu.vn/ https://moha.gov.vn/ https://www.mof.gov.vn/
https://dichvucong.gov.vn/ https://www.topcv.vn/ https://careerviet.vn/ https://vietnambiz.vn/ https://www.w3schools.com/ https://stackoverflow.com/questions/tagged/excel https://www.mssqltips.com/ https://linuxhandbook.com/
https://www.digitalocean.com/community/ https://www.contextures.com/ https://trumpexcel.com/ https://chandoo.org/ https://www.excel-easy.com/ https://hocexcel.online/ https://gitexcel.com/ https://viblo.asia/ https://topdev.vn/blog/
https://www.unitop.com.vn/ https://funix.edu.vn/chia-se-kien-thuc/ https://quantrimang.com/ https://www.markdownguide.org/ https://yaml.org/ https://httpwg.org/ https://jsonapi.org/""".split()
if "more" in sys.argv:
    WORK, CODE = MORE, []


def main(minutes):
    index = WebIndex("data/search")
    web_settings.apply(index, web_settings.clean({"sites": [{"url": u, "size": "small"} for u in WORK + CODE], "max_gb": 5}))
    crawler, end = CrawlerProcess(index), time.monotonic() + minutes * 60
    crawler.start()
    while time.monotonic() < end:
        time.sleep(60)
        print(index.counts().__len__(), sum(n for n, _ in index.counts().values()), "pages", flush=True)
    crawler.close()
    db = index.reader()
    for site in index.sites():
        n = dict(db.execute("SELECT state, COUNT(*) FROM pages WHERE site=? GROUP BY state", (site["id"],)))
        rows = db.execute("SELECT title, length(body) FROM pages WHERE site=? AND state=? ORDER BY id", (site["id"], READ)).fetchall()
        sizes = [s or 0 for _, s in rows]
        print(f"{site['url']}\t{n.get(READ, 0)} read, {n.get(OUT, 0)} out, {n.get(KNOWN, 0)} known, text {statistics.median(sizes) if sizes else 0:.0f}, "
              f"with 800 or more {sum(s >= 800 for s in sizes)}. {site['note'] or ''} | " + " | ".join(str(t)[:60] for t, _ in rows[3:6]))
    print(f"{index.bytes() / 1e6:.0f} MB")


if __name__ == "__main__":
    main(float(sys.argv[1]))
