"""Topics that an admin switches on for the own web index: ready lists of websites that it then reads in depth. An index of the wider web
has a few pages of each website, which is too little for questions about work or code. Each website was visited before it came on a list."""

SIZE = "medium"     # web_index.SIZES
PAGE_KB = 14        # that a page takes in the index, words included

TOPICS = {
    "work-vietnam": ("Work in Vietnam", "Wages, leave, insurance, tax and labor law, in Vietnamese", """
        https://luathoangphi.vn/ https://ketoanthienung.net/"""),
    "programming": ("Programming", "Languages, databases, Git, Docker, the command line and Excel formulas", """
        https://git-scm.com/ https://docs.docker.com/ https://www.postgresql.org/ https://www.sqlservertutorial.net/ https://exceljet.net/"""),
}


def websites(topics) -> list:
    """[{"url", "size"}] of the topics that are on, as in the settings."""
    return [{"url": url, "size": SIZE} for topic in topics for url in TOPICS[topic][2].split()]


ALL = frozenset(site["url"] for site in websites(TOPICS))
