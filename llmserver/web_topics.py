"""Topics that an admin switches on for the own web index: ready lists of websites that it then reads in depth. An index of the wider web
has a few pages of each website, which is too little for questions about work or code. The crawler visited all of these before they came on a
list. Those that turned it away aren't here, however good they are: thuvienphapluat.vn, luatminhkhue.vn, stackoverflow.com, mssqltips.com."""

from typing import NamedTuple

SIZE = "topic"      # web_index.SIZES
PAGE_KB = 17        # that a page takes in the index, with its words and the addresses that it brings


class Topic(NamedTuple):
    title: str
    about: str
    pages: int      # about as many can be read: some of the websites have fewer than their size allows
    websites: str


TOPICS = {
    "work-vietnam": Topic("Work in Vietnam", "Wages, leave, insurance, tax and labor law, in Vietnamese", 24_000, """
        https://luatvietnam.vn/ https://luathoangphi.vn/ https://luatduonggia.vn/ https://luatsux.vn/ https://luatquanghuy.vn/
        https://xaydungchinhsach.chinhphu.vn/ https://chinhsachonline.chinhphu.vn/ https://www.gdt.gov.vn/ https://baohiemxahoidientu.vn/ https://ebh.vn/
        https://ketoanthienung.net/ https://ketoanleanh.edu.vn/ https://ketoananpha.vn/ https://amis.misa.vn/ https://einvoice.vn/tin-tuc/
        https://tanca.io/blog/"""),
    "programming": Topic("Programming", "Languages, databases, Git, Docker, the command line and Excel formulas", 41_000, """
        https://docs.python.org/3/ https://www.pythontutorial.net/ https://pandas.pydata.org/docs/
        https://developer.mozilla.org/en-US/docs/Web/ https://nodejs.org/api/ https://react.dev/ https://www.typescriptlang.org/docs/
        https://go.dev/doc/ https://doc.rust-lang.org/book/ https://learn.microsoft.com/en-us/dotnet/csharp/ https://learn.microsoft.com/en-us/powershell/
        https://learn.microsoft.com/en-us/sql/t-sql/ https://www.sqlservertutorial.net/ https://www.sqlshack.com/
        https://www.postgresql.org/docs/current/ https://www.sqlite.org/ https://dev.mysql.com/doc/refman/8.4/en/
        https://git-scm.com/docs/ https://git-scm.com/book/en/v2/ https://www.atlassian.com/git/tutorials/
        https://docs.docker.com/ https://kubernetes.io/docs/ https://nginx.org/en/docs/ https://man7.org/linux/man-pages/
        https://www.geeksforgeeks.org/ https://www.freecodecamp.org/news/ https://www.regular-expressions.info/
        https://www.w3schools.com/ https://viblo.asia/
        https://exceljet.net/ https://www.ablebits.com/ https://www.excel-easy.com/ https://hocexcel.online/ https://support.microsoft.com/en-us/"""),
}


def websites(topics) -> list:
    """[{"url", "size"}] of the topics that are on, as in the settings."""
    return [{"url": url, "size": SIZE} for topic in topics for url in TOPICS[topic].websites.split()]


ALL = frozenset(site["url"] for site in websites(TOPICS))
