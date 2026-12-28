"""Which websites of the wider web are visited first, and which never: a start list of websites that answer questions, and what the
name of a website says about it. The list of the most visited websites alone begins with shops, sign-in pages, films and games."""
import re

# Encyclopedias, news, authorities, health, money, technology, daily life. Everything else comes by the number of its visitors.
_VIETNAMESE = """vnexpress.net tuoitre.vn thanhnien.vn dantri.com.vn vietnamnet.vn baochinhphu.vn xaydungchinhsach.chinhphu.vn chinhphu.vn nhandan.vn
vtv.vn vov.vn laodong.vn nld.com.vn tienphong.vn baotintuc.vn vietnamplus.vn sggp.org.vn cafef.vn vneconomy.vn vietstock.vn cafebiz.vn
thuvienphapluat.vn luatvietnam.vn luatminhkhue.vn nso.gov.vn sbv.gov.vn moh.gov.vn moet.gov.vn mof.gov.vn gdt.gov.vn baohiemxahoi.gov.vn
dichvucong.gov.vn bocongan.gov.vn evn.com.vn nchmf.gov.vn thoitiet.vn vinmec.com nhathuoclongchau.com.vn hellobacsi.com medlatec.vn vnvc.vn
youmed.vn suckhoedoisong.vn topcv.vn tinhte.vn genk.vn quantrimang.com thegioididong.com dienmayxanh.com vietjack.com loigiaihay.com hocmai.vn
vietcombank.com.vn bidv.com.vn webgia.com giavang.org sjc.com.vn minhngoc.net.vn vietnamtourism.gov.vn vinpearl.com ivivu.com mia.vn cooky.vn
amis.misa.vn ketoanthienung.net bongda.com.vn 24h.com.vn vietnamairlines.com dsvn.vn vexere.com"""
_ENGLISH = """britannica.com bbc.com bbc.co.uk reuters.com apnews.com theguardian.com npr.org aljazeera.com cnn.com nasa.gov noaa.gov weather.gov
nih.gov medlineplus.gov cdc.gov who.int nhs.uk mayoclinic.org clevelandclinic.org healthline.com webmd.com drugs.com un.org worldbank.org imf.org
europa.eu gov.uk usa.gov loc.gov si.edu nationalgeographic.com history.com worldatlas.com worldometers.info ourworldindata.org timeanddate.com
investopedia.com tradingeconomics.com xe.com x-rates.com developer.mozilla.org docs.python.org python.org learn.microsoft.com stackoverflow.com
w3schools.com geeksforgeeks.org realpython.com postgresql.org nodejs.org go.dev rust-lang.org kubernetes.io docs.docker.com git-scm.com github.blog
react.dev exceljet.net endoflife.date support.google.com support.microsoft.com support.apple.com wikihow.com howstuffworks.com khanacademy.org
merriam-webster.com dictionary.cambridge.org nobelprize.org imdb.com espn.com fifa.com olympics.com allrecipes.com seriouseats.com lonelyplanet.com
techcrunch.com theverge.com arstechnica.com nature.com sciencedaily.com space.com smithsonianmag.com fao.org"""
_LISTS = {"vi": tuple(_VIETNAMESE.split()), "en": tuple(_ENGLISH.split())}

_ADULT = re.compile(
    r"porn|xxx|x-x-x|xvideo|xvidio|xnxx|xhamster|hentai|redtube|youjizz|spankbang|chaturbate|stripchat|livejasmin|bongacams|onlyfans|fansly|rule34|"
    r"brazzers|erome|motherless|camgirl|camwhore|phimsex|vlxx|sextop|sextube|sexviet|sexhd|sexvid|sexcam|livesex|missav|bokep|fuck|pussy|blowjob|nsfw|bdsm|"
    r"incest|erot(?:ic|ik|hot|om\b|erest)|escort|doujin|milf(?!ord)|skokka|thothub|horny|nudes|nude\.|cityheaven|(?<!es)(?<!dle)(?<!sus)(?<!wes)sexy|"
    r"adult(?:work|friend|empire|dvd|com|deepf|pixie|blog|hub|video|game|prime)|jav(?:hd|tube)|jav\.\w+$|"
    r"(?:^|[.-])(?:jav(?!a(?:script|\.|-|d|l|t|e|now|$)|el|ie|vn)\w|nude)|(?:^|[.-])(?:sex|jav|milfs?|escorts?|boobs|cam4)(?:[.-]|\d*\.)|\.(?:tube|xxx|porn|sex|adult)$")
# Casinos and bets. Lotteries stay: many people ask for their results.
_GAMBLING = re.compile(
    r"casino|slot(?:gacor|online|88|777)|(?:^|[.-])slots?[.\d-]|togel|baccarat|nhacai|nha-cai|cacuoc|sportsbet|betting|1xbet|poker|gacor|jackpot|roulette|"
    r"bookmaker|judi(?:online|bola|slot)|toto(?:\d|slot)|\wbet\d+\.|(?:^|[.\d-])\d*bet\d*[.-]|bet(?:365|way|fair|ano|sson|win|king|nacional|xchange)|"
    r"188bet|w88|fb88|8xbet|bk8|sunwin|go88|789club|kubet|jun88|new88|okvip|b52club|rikvip")
# Hosts where people sign in, pay or run a program: there is nothing to read without an account.
_PROGRAM = re.compile(
    r"^(?:www\d*\.)?(?:sso|auth|oauth|log-?in|sign-?in|sign-?up|ids?|idp|accounts?|secure|webmail|mail|e?portal|lms|apps?|api|gateway|track|tracking|vpn|"
    r"my|admin|console|dashboard|checkout|pay|payments?|cdn|static|img|images|ads|go|links?|click|r|t|s|webapp|online|members?|clients?|customer|"
    r"students?|passport|connect|register|booking|forms?|survey|jira|gitlab|remote|citrix|owa|cas|adfs|aulavirtual|moodle|e-?learning|campus|classroom|"
    r"sis|erp|crm|hr|payroll|internetbanking|e-?banking|netbank)\d*\.")
_READING = re.compile(r"(?:^|\.)(?:gov|edu|ac|int|org)(?:\.\w\w)?$|(?:^|\.)(?:docs?|help|support|developers?|learn|blogs?|news|wiki)\.|wiki|(?:^|[.-])bao[a-z]{3,}")
_LANGUAGE = re.compile(r"^(?:www\.)?(ar|bg|bn|cs|da|de|el|es|fa|fi|fr|he|hi|hu|id|it|ja|jp|ko|kr|ms|nl|no|pl|pt|ro|ru|sv|th|tr|uk|zh|cn|tw|vi|en)\.(?=.*\.)")
FIRST, PROGRAM, READING, FOREIGN = -60, 25, -8, 60      # places in the order of visits


def start_list(languages) -> list:
    """Websites that are visited before all others."""
    return [host for language, hosts in _LISTS.items() if not languages or language in languages for host in hosts]


_KNOWN = frozenset(host for hosts in _LISTS.values() for host in hosts)


def listed(host: str) -> bool:
    """Whether it, or the website that it belongs to, is on the start list."""
    host = host.partition(":")[0].removeprefix("www.")
    return host in _KNOWN or host.partition(".")[2] in _KNOWN


def unwanted(host: str) -> bool:
    """Pornography and gambling, by their names."""
    host = host.lower().partition(":")[0]
    return bool(_ADULT.search(host) or _GAMBLING.search(host)) and not listed(host)


def places(host: str, languages) -> int:
    """How much earlier (less than 0) or later its first pages are visited."""
    host = host.lower().partition(":")[0]
    if listed(host):
        return FIRST
    m = _LANGUAGE.match(host)
    foreign = FOREIGN if m and languages and {"jp": "ja", "kr": "ko", "cn": "zh", "tw": "zh"}.get(m[1], m[1]) not in languages else 0
    return foreign + (PROGRAM if _PROGRAM.match(host) else READING if _READING.search(host) else 0)
