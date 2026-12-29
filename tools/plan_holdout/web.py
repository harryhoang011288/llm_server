"""Two-fact public calculations for the live web holdout, independent of the answer planner."""
from decimal import Decimal
import operator

from tools.plan_challenge import Scenario


# The private key gives the natural calculation order, not necessarily the order of the question.
# Each entry has a slug, language, input/output units, two subject:fact=value records, and a question.
# In a ratio a/b the numerator is always the first fact. No operands go into the prompt.
_DATA = """
[crewed-flight]
moon-landings|en|year>calendar years|Apollo 17:lunar landing=1972 - Apollo 11:lunar landing=1969|How many calendar years separated the first and last crewed Apollo landings on the Moon?
shuttle-crews|vi|astronauts|STS-1:crew=2 + STS-135:crew=4|Nếu cộng số phi hành gia trên chuyến đầu và chuyến cuối của chương trình tàu con thoi NASA thì được bao nhiêu lượt người?
spacewalk-gap|en|year>calendar years|Ed White:spacewalk=1965 - Alan Shepard:spaceflight=1961|Subtract the year of Alan Shepard's first spaceflight from the year Ed White made the first American spacewalk.
station-start|vi|year>calendar years|Expedition 1:arrival=2000 - Zarya:launch=1998|Tính chênh lệch giữa năm phóng mô-đun Zarya và năm đoàn Expedition 1 tới Trạm Vũ trụ Quốc tế.
two-capsules|en|crew members|Apollo 13:crew=3 + Gemini 4:crew=2|A display needs a portrait for every crew member on Apollo 13 and Gemini 4. How many portraits are needed?

[planetary-exploration]
voyager-encounters|en|year>calendar years|Voyager 2:Neptune flyby=1989 - Voyager 2:Uranus flyby=1986|Find Voyager 2's flyby years for Uranus and Neptune. How far apart were they by calendar year?
mars-rovers|vi|year>calendar years|Perseverance:Mars landing=2021 - Curiosity:Mars landing=2012|Lấy năm xe Perseverance hạ cánh trên sao Hỏa trừ năm xe Curiosity hạ cánh trên hành tinh đó.
comet-mission|en|year>calendar years|Philae:comet landing=2014 - Rosetta:launch=2004|For ESA's Rosetta mission, calculate the difference between its launch year and the year Philae landed on the comet.
pluto-cruise|vi|year>calendar years|New Horizons:Pluto flyby=2015 - New Horizons:launch=2006|Chuyến bay ngang sao Diêm Vương của New Horizons diễn ra sau lần phóng tàu bao nhiêu năm nếu chỉ tính theo năm dương lịch?
telescope-generations|en|year>calendar years|James Webb Space Telescope:launch=2021 - Hubble Space Telescope:launch=1990|Compare the launch years of the Hubble and James Webb space telescopes. Give the later year minus the earlier year.

[solar-system]
inner-moons|en|natural satellites|Mars:moons=2 + Earth:moon=1|How many regular natural moons orbit Earth and Mars in total? Exclude temporary captures and artificial satellites.
ice-giant-discoveries|vi|year>calendar years|Neptune:discovery=1846 - Uranus:discovery=1781|Lấy năm phát hiện sao Hải Vương trừ năm William Herschel phát hiện sao Thiên Vương.
mercury-venus|en|Earth days|Venus:orbital period=225 - Mercury:orbital period=88|How much longer is a Venus year than a Mercury year in Earth days? Round each orbital period to the nearest whole Earth day before subtracting.
giant-orbits|vi|Earth years|Neptune:orbital period=165 - Uranus:orbital period=84|Tra chu kỳ quỹ đạo của sao Hải Vương và sao Thiên Vương. Làm tròn từng chu kỳ đến năm Trái Đất gần nhất rồi tính hiệu dương.
planet-ranks|en|orbital positions|Saturn:planet from the Sun=6 - Mars:planet from the Sun=4|In the usual outward ordering from the Sun, how many orbital positions apart are Saturn and Mars? Subtract their ordinal numbers.

[atomic-structure]
battery-protons|vi|protons|lithium:atomic number=3 + cobalt:atomic number=27|Một nguyên tử liti và một nguyên tử coban có tổng cộng bao nhiêu proton? Dùng số hiệu nguyên tử của từng nguyên tố.
coin-metals|en|atomic number>protons|copper:atomic number=29 - nickel:atomic number=28|How many more protons are in a copper nucleus than in a nickel nucleus? Use their atomic numbers.
noble-gas-electrons|en|atomic number>electrons|xenon:atomic number=54 - neon:atomic number=10|Use the atomic numbers of neon and xenon. How many extra electrons does the neutral xenon atom have?
precious-pair|vi|atomic number>protons|gold:atomic number=79 + silver:atomic number=47|Dựa vào số hiệu nguyên tử, tính tổng số proton trong một hạt nhân vàng và một hạt nhân bạc.
semiconductor-gap|en|atomic number|germanium:atomic number=32 - silicon:atomic number=14|By how much does the atomic number of germanium exceed that of silicon?

[molecular-composition]
carbon-dioxide-water|en|atoms|carbon dioxide:atoms per molecule=3 + water:atoms per molecule=3|One molecule of carbon dioxide and one molecule of water contain how many atoms altogether? Cite each molecular formula or atom count.
sugars|vi|carbon atoms|sucrose:carbon atoms=12 - glucose:carbon atoms=6|Từ công thức phân tử, tính một phân tử saccarozơ có nhiều hơn một phân tử glucozơ bao nhiêu nguyên tử cacbon.
solvent-hydrogen|en|hydrogen atoms|ethanol:hydrogen atoms=6 + methanol:hydrogen atoms=4|Count the hydrogen atoms in one molecule each of ethanol and methanol, then add the counts. Use molecular formulas.
fuel-oxygen|vi|oxygen atoms|ozone:oxygen atoms=3 - oxygen molecule:oxygen atoms=2|Một phân tử ozon có nhiều hơn một phân tử oxy thông thường bao nhiêu nguyên tử oxy? Dùng công thức của hai dạng.
hydrocarbon-ratio|en|carbon atoms>ratio|benzene:carbon atoms=6 / ethane:carbon atoms=2|Using molecular formulas, how many times as many carbon atoms are there in benzene as in ethane, per molecule?

[metrology]
survey-mile|en|feet/mi,inches/ft>inches|statute mile:feet=5280 * foot:inches=12|Starting from feet per statute mile and inches per foot, work out the number of inches in a statute mile.
nautical-international|vi|metres|nautical mile:metres=1852 - international mile:metres=1609.344|Một hải lý quốc tế dài hơn một dặm Anh quốc tế bao nhiêu mét? Dùng các định nghĩa chính xác, không làm tròn.
land-area|en|square metres>ratio|hectare:square metres=10000 / are:square metres=100|How many ares fit into a hectare? Divide their standard areas in square metres.
chain-yard|en|yards/chain,feet/yard>feet|Gunter's chain:yards=22 * yard:feet=3|Convert a Gunter's chain to feet by multiplying yards per chain by feet per yard.
imperial-mass|vi|pounds/stone,ounces/pound>ounces|stone:pounds=14 * avoirdupois pound:ounces=16|Một stone tương đương bao nhiêu ounce avoirdupois? Dùng hệ số pound trong một stone và ounce trong một pound.

[customary-measures]
tea-service|en|fluid ounces|imperial gallon:imperial fluid ounces=160 - imperial pint:imperial fluid ounces=20|If one imperial pint is poured from a full imperial gallon, how many imperial fluid ounces remain? Look up both capacities in imperial fluid ounces.
us-kitchen|vi|tablespoons/cup,teaspoons/tablespoon>teaspoons|US cup:tablespoons=16 * US tablespoon:teaspoons=3|Theo đơn vị nấu ăn thông dụng của Mỹ, tính số thìa cà phê trong một cup qua hai hệ số liên quan đến thìa canh.
ton-difference|en|pounds|long ton:pounds=2240 - short ton:pounds=2000|What is the difference in avoirdupois pounds between a British long ton and a US short ton?
gold-grains|en|grains|troy ounce:grains=480 - avoirdupois ounce:grains=437.5|When a bullion dealer says ounce, how many more grains does a troy ounce contain than an avoirdupois ounce?
wine-case|vi|millilitres>ratio|magnum:millilitres=1500 / standard wine bottle:millilitres=750|Một chai magnum rượu vang bằng bao nhiêu chai vang tiêu chuẩn? Lấy tỉ số thể tích tính bằng mililít.

[time-standards]
julian-century|en|days/year,years/century>days|Julian year:days=365.25 * century:years=100|How many days are in an astronomical Julian century? Use the fixed Julian year in days and the number of years per century.
day-seconds|vi|hours/day,seconds/hour>seconds|day:hours=24 * hour:seconds=3600|Tính số giây của một ngày tiêu chuẩn, bỏ qua giây nhuận. Nhân số giờ trong ngày với số giây trong giờ.
leap-cycle|en|days|Gregorian leap year:days=366 + Gregorian common year:days=365|How many days are covered by a common year followed by a leap year in the Gregorian calendar?
olympiad-months|vi|years,months/year>months|Olympiad:years=4 * calendar year:months=12|Một kỳ Olympiad theo định nghĩa của IOC kéo dài bao nhiêu tháng? Dùng độ dài kỳ tính bằng năm và số tháng trong năm.
solar-year-shift|en|minutes|solar day:minutes=1440 - sidereal day:minutes=1436|Compare a mean solar day and a sidereal day on Earth. Round each to whole minutes and subtract the shorter from the longer.

[paper-sizes]
poster-area|en|mm>square mm|A2:width=420 * A2:height=594|What is the nominal area of an ISO A2 poster in square millimetres? Find and multiply its two edge lengths.
letter-legal|vi|inches|US Legal:long edge=14 - US Letter:long edge=11|Với giấy văn phòng Mỹ, cạnh dài của khổ Legal dài hơn cạnh dài của khổ Letter bao nhiêu inch?
business-card|en|mm>square mm|ISO ID-1:width=85.60 * ISO ID-1:height=53.98|For the ISO ID-1 card format, calculate the bounding rectangle area in square millimetres from the nominal dimensions, ignoring rounded corners.
a4-b5|en|mm|A4:short edge=210 - ISO B5:short edge=176|How many millimetres wider is portrait ISO A4 paper than portrait ISO B5 paper? Use nominal widths, not Japanese B-series sizes.
envelope-clearance|vi|mm|C4 envelope:long edge=324 - A4 paper:long edge=297|Theo chuẩn ISO, chiều dài phong bì C4 lớn hơn chiều dài tờ A4 bao nhiêu milimét? So sánh hai cạnh dài danh định.

[display-standards]
full-hd|en|pixels>pixels|Full HD:horizontal pixels=1920 * Full HD:vertical pixels=1080|How many pixels are in one Full HD frame? Find the standard horizontal and vertical pixel counts and multiply them.
cinema-uhd|vi|pixels|DCI 4K:horizontal pixels=4096 - UHD 4K:horizontal pixels=3840|Tính chênh lệch chiều ngang theo pixel giữa khung hình DCI 4K đầy đủ và UHD 4K dành cho TV.
display-aspect|en|pixels>ratio|WUXGA:horizontal resolution=1920 / WUXGA:vertical resolution=1200|Find the WUXGA display dimensions in pixels. Divide width by height and report the exact decimal ratio.
hd-step|en|pixels|HD 720p:width=1280 - standard VGA:width=640|How many additional pixel columns does standard widescreen HD have compared with classic square-pixel VGA? Use the standard 720p HD format.
eight-k|vi|pixels|8K UHD:height=4320 + 4K UHD:height=2160|Xếp dọc một khung hình 8K UHD và một khung hình 4K UHD ở độ phân giải gốc. Tổng chiều cao theo pixel là bao nhiêu?

[digital-storage]
byte-gap|en|bytes|kibibyte:bytes=1024 - kilobyte:decimal bytes=1000|Using the IEC binary prefix and the SI decimal prefix, find the excess bytes in a kibibyte over a kilobyte.
packet-headroom|vi|bytes|IPv6:fixed header=40 - IPv4:minimum header=20|Theo các RFC, phần đầu cố định của IPv6 dài hơn phần đầu tối thiểu của IPv4 bao nhiêu byte?
pcm-audio|en|samples/sec,bits/sample>bits/sec|CD audio:sample rate=44100 * CD audio:bit depth=16|Compute the raw PCM bit rate in bits per second for one channel of audio CD data from the standard sample rate and bit depth. Exclude coding overhead.
address-space|en|bits|IPv6:address length=128 - IPv4:address length=32|How many additional bits are in an IPv6 address compared with an IPv4 address? Ignore the notation used to print them.
ethernet-id|vi|bits>bytes|MAC-48:address length=48 / byte:bits=8|Địa chỉ MAC chuẩn Ethernet dài bao nhiêu byte? Lấy số bit của địa chỉ chia cho số bit trong byte.

[technical-history]
early-processors|en|year>calendar years|Intel 8086:introduced=1978 - Intel 4004:introduced=1971|How many calendar years apart were Intel's commercial introductions of the 4004 and 8086 processors?
browser-debut|vi|year>calendar years|Google Chrome:first release=2008 - Mozilla Firefox:version 1.0=2004|Lấy năm phát hành công khai lần đầu của Chrome trừ năm phát hành Firefox phiên bản 1.0.
home-computers|en|year>calendar years|Macintosh:introduction=1984 - IBM PC:introduction=1981|Calculate the gap between the launch years of the original IBM Personal Computer and Apple's original Macintosh.
languages|en|year>calendar years|Python:first public release=1991 - C++:first commercial release=1985|Subtract the year of the first commercial release of C++ from the year of Python's first public release.
phones|vi|year>calendar years|iPad:US launch=2010 - iPhone:US launch=2007|Lấy năm mở bán iPad đời đầu tại Mỹ trừ năm mở bán iPhone đời đầu tại Mỹ. Chỉ xét năm dương lịch.

[network-history]
web-standards|en|year>calendar years|RFC 9110:published=2022 - RFC 2616:published=1999|Find the publication years of RFC 2616 and RFC 9110. How far apart are they, measuring by calendar year?
online-archives|vi|year>calendar years|Wikipedia:launch=2001 - Internet Archive:founded=1996|Wikipedia ra mắt sau năm thành lập Internet Archive bao nhiêu năm? Chỉ dùng năm dương lịch.
social-networks|en|year>calendar years|Instagram:launch=2010 - Facebook:launch=2004|For a social history timeline, subtract the year Facebook launched at Harvard from Instagram's original launch year.
mail-birthday|en|year>calendar years|Gmail:launch=2004 - Hotmail:launch=1996|What is the difference between the years Hotmail and Gmail first became available, counting the Gmail invitation beta?
web-foundations|vi|year>calendar years|World Wide Web Consortium:founded=1994 - World Wide Web:proposal=1989|Tính hiệu giữa năm W3C được thành lập và năm Tim Berners-Lee nộp đề xuất Web đầu tiên tại CERN.

[mathematical-objects]
polyhedron-edges|en|edges|icosahedron:edges=30 + cube:edges=12|For a wire-frame model of a regular icosahedron alongside a cube, how many edges must be made if they share none?
platonic-faces|vi|faces|dodecahedron:faces=12 - octahedron:faces=8|So sánh số mặt của hai khối đa diện đều có tên quốc tế là dodecahedron và octahedron. Hãy tính hiệu dương.
polyhedron-vertices|en|vertices>ratio|cube:vertices=8 / tetrahedron:vertices=4|How many times as many vertices does a cube have as a tetrahedron? Divide the two vertex counts.
football-panels|vi|panels|truncated icosahedron:hexagons=20 + truncated icosahedron:pentagons=12|Một quả bóng theo dạng truncated icosahedron cổ điển có bao nhiêu mảnh ghép? Cộng số ngũ giác và số lục giác.
solid-diagonals|en|diagonals|cube:face diagonals=12 - cube:space diagonals=4|By how many do all the face diagonals of a cube outnumber its space diagonals? Count each line segment once.

[board-games]
draughts-chess|en|squares|international draughts:board squares=100 - chess:board squares=64|How many more unit squares are on an international draughts board than on a chessboard? Include squares of both colours.
go-grid|vi|lines>intersections|standard Go board:vertical lines=19 * standard Go board:horizontal lines=19|Một bàn cờ vây tiêu chuẩn cỡ đầy đủ có bao nhiêu giao điểm? Tra số đường ngang và đường dọc rồi nhân.
backgammon-pieces|en|checkers/player,players>checkers|backgammon:checkers per player=15 * backgammon:players=2|Work out the total number of checkers in a standard backgammon game from the number per player and the number of players.
chess-minors|en|pieces|chess:bishops per side=2 + chess:knights per side=2|One player sets aside all their bishops and knights from the initial chess position. How many pieces did they set aside? Cite both counts.
scrabble-opening|vi|tiles|English Scrabble:tiles=100 - Scrabble:rack capacity=7|Từ một bộ Scrabble tiếng Anh đầy đủ, lấy đủ quân cho khay đầu tiên của một người. Còn bao nhiêu quân chưa rút?

[tabletop-games]
cards-jokers|en|cards|standard deck:cards without jokers=52 + standard deck:usual jokers=2|Add the usual jokers in a standard retail pack to a standard French-suited deck. What is the combined card count?
bridge-deal|vi|cards,players>cards per player|contract bridge:deck size=52 / contract bridge:players=4|Trong một ván bridge hợp đồng, mỗi người nhận bao nhiêu lá nếu chia hết bộ bài theo số người chơi tiêu chuẩn?
domino-sets|en|tiles|double-nine dominoes:tiles=55 - double-six dominoes:tiles=28|How many extra tiles come in a complete double-nine domino set compared with a complete double-six set?
monopoly-decks|en|cards|classic Monopoly:Chance cards=16 + classic Monopoly:Community Chest cards=16|For classic US Monopoly, total the Chance and Community Chest cards supplied, ignoring property deeds.
mahjong-sets|vi|tiles|Chinese mahjong:full set=144 - Japanese riichi mahjong:standard tiles=136|Bộ mạt chược Trung Quốc đầy đủ có hoa và mùa nhiều hơn bộ riichi Nhật tiêu chuẩn không hoa bao nhiêu quân?

[team-sizes]
outfield-football|en|players|association football:starting players=11 - futsal:starting players=5|Compare the full starting lineups for one side in association football and futsal, counting goalkeepers. How many larger is the first?
rugby-formats|vi|players|rugby union:players per side=15 - rugby league:players per side=13|Số cầu thủ trên sân của một bên rugby union chuẩn nhiều hơn rugby league chuẩn bao nhiêu người khi đủ đội hình?
court-rosters|en|players|indoor volleyball:on-court players per team=6 + basketball:on-court players per team=5|For a display, combine the on-court starters from one indoor volleyball team and one basketball team. How many people is that?
field-squads|vi|players|baseball:defensive players=9 + cricket:fielding players=11|Cộng số người có mặt trên sân của một đội phòng thủ bóng chày chuẩn và một đội bắt bóng cricket đầy đủ.
water-players|en|players|water polo:players in water per team=7 - beach volleyball:players per side=2|How many more active players does one full water polo side have than one beach volleyball side? Include the keeper, exclude substitutes.

[playing-surfaces]
badminton-width|en|metres|badminton doubles:court width=6.1 - badminton singles:court width=5.18|How much width in metres is added across the full badminton court when switching from singles to doubles? Use BWF metric dimensions.
basketball-floor|vi|metres>square metres|FIBA court:length=28 * FIBA court:width=15|Theo FIBA, sân bóng rổ tiêu chuẩn có diện tích mặt thi đấu hình chữ nhật bằng bao nhiêu mét vuông? Dùng chiều dài và chiều rộng.
tennis-alley|en|feet|doubles tennis:court width=36 - singles tennis:court width=27|Using ITF court dimensions in feet, calculate the combined width of both doubles alleys from the singles and doubles widths.
volleyball-area|en|metres>square metres|indoor volleyball court:length=18 * indoor volleyball court:width=9|For an indoor volleyball regulation playing court, what floor area in square metres lies inside its outer rectangle? Exclude the free zone.
handball-shape|vi|metres>ratio|team handball court:length=40 / team handball court:width=20|Tìm kích thước sân bóng ném trong nhà theo IHF. Tính tỉ số chiều dài trên chiều rộng.

[match-timing]
basketball-clock|en|minutes|NBA:quarter length=12 - FIBA:quarter length=10|How many minutes longer is a regulation NBA quarter than a regulation FIBA quarter?
hockey-clock|vi|periods,minutes/period>minutes|NHL:regulation periods=3 * NHL:minutes per period=20|Trận NHL có bao nhiêu phút thi đấu chính thức? Nhân số hiệp với số phút mỗi hiệp, không tính nghỉ và hiệp phụ.
futsal-clock|en|minutes|association football:regulation half minutes=45 - futsal:regulation half minutes=20|Compare one senior regulation half of association football with one senior futsal half. Subtract the scheduled minutes, ignoring stoppages.
rugby-time|vi|halves,minutes/half>minutes|rugby union:halves=2 * rugby union:minutes per half=40|Trận rugby union người lớn tiêu chuẩn có bao nhiêu phút thi đấu theo lịch? Dùng số hiệp và số phút mỗi hiệp.
american-halves|en|minutes|NFL:regulation quarter=15 + NBA:regulation quarter=12|A broadcaster shows one regulation quarter each of NFL football and NBA basketball. How many game-clock minutes are covered altogether?

[football-finals]
qatar-final|en|goals|Argentina:2022 World Cup final after extra time=3 + France:2022 World Cup final after extra time=3|How many total goals did Argentina and France score in the 2022 men's FIFA World Cup final through extra time? Exclude shootout kicks.
france-croatia|vi|goals|France:2018 World Cup final=4 - Croatia:2018 World Cup final=2|Trong trận chung kết World Cup bóng đá nam năm 2018, Pháp thắng Croatia cách biệt bao nhiêu bàn? Dùng số bàn của từng đội.
women-canada|en|goals|United States:2015 Women's World Cup final=5 + Japan:2015 Women's World Cup final=2|Add both sides' goal counts in the 2015 FIFA Women's World Cup final between the US and Japan.
england-germany|en|goals|England:1966 World Cup final=4 - West Germany:1966 World Cup final=2|Use the final score after extra time at Wembley in the 1966 men's World Cup to calculate England's winning margin against West Germany.
mexico-final|vi|goals|Brazil:1970 World Cup final=4 + Italy:1970 World Cup final=1|Trận chung kết World Cup bóng đá nam năm 1970 giữa Brazil và Ý có tổng cộng bao nhiêu bàn thắng? Hãy dẫn số bàn mỗi đội.

[championship-scores]
rugby-paris|en|points|South Africa:2023 Rugby World Cup final=12 - New Zealand:2023 Rugby World Cup final=11|Use the final in Paris at the 2023 men's Rugby World Cup to calculate South Africa's point margin over New Zealand.
rugby-japan|vi|points|South Africa:2019 Rugby World Cup final=32 + England:2019 Rugby World Cup final=12|Cộng điểm của Nam Phi và Anh trong trận chung kết Rugby World Cup nam năm 2019 tại Nhật Bản.
super-bowl|en|points|Kansas City Chiefs:Super Bowl LVIII=25 - San Francisco 49ers:Super Bowl LVIII=22|Determine the final point gap between Kansas City and San Francisco in Super Bowl LVIII, including overtime.
basketball-paris|vi|points|United States:Paris 2024 men's basketball final=98 + France:Paris 2024 men's basketball final=87|Trong trận tranh huy chương vàng bóng rổ nam tại Olympic Paris 2024, đội Mỹ và Pháp ghi tổng cộng bao nhiêu điểm?
wimbledon|en|games|Isner:Wimbledon 2010 fifth set=70 + Mahut:Wimbledon 2010 fifth set=68|From Isner and Mahut's individual game counts, total the games in the deciding set of their 2010 Wimbledon singles match.

[olympic-medals]
us-podium|en|medals|United States:Paris 2024 gold=40 + United States:Paris 2024 silver=44|At the close of the Paris 2024 Summer Olympics, how many US medals were gold or silver combined? Use medal-table counts.
china-bronze-gap|vi|medals|China:Paris 2024 gold=40 - China:Paris 2024 bronze=24|Khi Olympic Paris 2024 kết thúc, Trung Quốc có nhiều hơn bao nhiêu huy chương vàng so với huy chương đồng?
france-japan|en|medals|Japan:Paris 2024 gold=20 - France:Paris 2024 gold=16|Using the closing Paris 2024 medal table, how many more Olympic gold medals did Japan win than host France?
australia-total|vi|medals|Australia:Paris 2024 silver=19 + Australia:Paris 2024 bronze=16|Tính tổng số huy chương không phải vàng của đoàn Úc ở Olympic Paris 2024 khi đại hội bế mạc. Dùng số huy chương bạc và đồng.
britain-france|en|medals|Great Britain:Paris 2024 total=65 - France:Paris 2024 total=64|At the end of the Paris 2024 Olympics, subtract France's total medal count from Team GB's total, counting team medals once.

[athletics-records]
bolt-finals|vi|seconds|Usain Bolt:2009 Berlin 200 metres=19.19 - Usain Bolt:2009 Berlin 100 metres=9.58|Tại giải vô địch điền kinh thế giới Berlin 2009, thời gian chung kết chạy 200 m của Usain Bolt dài hơn thời gian chung kết 100 m bao nhiêu giây?
berlin-seoul|en|seconds|Florence Griffith Joyner:1988 Seoul 200 m world record=21.34 - Usain Bolt:2009 Berlin 200 m world record=19.19|Compare the ratified women's and men's outdoor 200 m world-record times set by Griffith Joyner in Seoul and Bolt in Berlin. Give the positive gap in seconds.
long-jump|en|metres|Mike Powell:Tokyo 1991 long jump=8.95 - Bob Beamon:Mexico City 1968 long jump=8.9|By how many metres did Mike Powell's 1991 world-record long jump surpass Bob Beamon's 1968 world-record jump?
triple-jump|vi|metres|Jonathan Edwards:Gothenburg 1995 triple jump world record=18.29 - Yulimar Rojas:Tokyo Olympics triple jump gold=15.67|Lấy thành tích kỷ lục nhảy ba bước nam của Jonathan Edwards ở Gothenburg 1995 trừ thành tích giành vàng Olympic Tokyo của Yulimar Rojas. Tính bằng mét.
paris-sprints|en|seconds|Julien Alfred:Paris 2024 100 m final=10.72 + Noah Lyles:Paris 2024 100 m final=9.79|Add the winning times for the women's and men's Olympic 100 m finals in Paris 2024. Use the official results to hundredths of a second.

[olympic-history]
tokyo-hosts|en|year>calendar years|Tokyo Olympics:actual opening of 2020 games=2021 - Tokyo Olympics:first summer games=1964|Calculate the calendar-year gap between Tokyo's first Summer Olympics and the actual opening of its delayed second edition. Do not use the branding year for the latter.
winter-debut|vi|year>calendar years|Chamonix:first Winter Olympics=1924 - Athens:first modern Olympics=1896|Lấy năm Thế vận hội mùa đông đầu tiên ở Chamonix trừ năm Thế vận hội hiện đại đầu tiên ở Athens.
summer-debuts|en|year>calendar years|skateboarding:Olympic debut actual year=2021 - BMX racing:Olympic debut=2008|How many calendar years after BMX racing did skateboarding first appear in Olympic competition? Use actual competition years.
paralympic-milestone|en|year>calendar years|first Winter Paralympics:held=1976 - first Summer Paralympics:Rome=1960|Subtract the year of the first Summer Paralympics in Rome from that of the inaugural Winter Paralympics in Sweden.
olympic-return|vi|year>calendar years|rugby sevens:Olympic debut=2016 - rugby union:last Olympic fifteens=1924|Tính số năm dương lịch từ lần cuối rugby mười lăm người xuất hiện tại Olympic đến lần đầu rugby bảy người thi đấu ở Olympic mùa hè.

[sport-scoring]
rugby-conversion|en|points|rugby union:try=5 + rugby union:conversion=2|In modern rugby union, what score results from a single try followed by a successful conversion? Add the two scoring values.
touchdown|vi|points|NFL:touchdown=6 + NFL:successful kicked extra point=1|Theo luật NFL, một touchdown và pha đá ghi điểm phụ thành công ngay sau đó đem lại tổng cộng bao nhiêu điểm?
basketball-combo|en|points|basketball:field goal beyond arc=3 + basketball:free throw=1|For an NBA player fouled on a successful field goal from beyond the arc, how many points result if the ensuing free throw is good? Cite both scoring rules.
snooker|en|points|snooker:black ball=7 + snooker:pink ball=6|A snooker player pots pink and then black to finish a clearance. Add their scoring values, ignoring any fouls.
cricket-boundary|vi|runs|cricket:boundary without bounce=6 - cricket:grounded boundary=4|Theo luật cricket, cú đánh bay qua biên không chạm đất đem lại nhiều hơn bao nhiêu run so với bóng chạm đất trước khi vượt biên? Bỏ qua các run phạt.

[writing-systems]
greek-latin|en|letters|modern English alphabet:letters=26 - modern Greek alphabet:letters=24|How many more letters are in the modern English alphabet than in the modern Greek alphabet? Ignore case.
vietnamese-russian|vi|letters|Russian alphabet:letters=33 - Vietnamese alphabet:letters=29|Bảng chữ cái tiếng Nga hiện đại nhiều hơn bảng chữ cái tiếng Việt hiện hành bao nhiêu chữ cái? Không tính riêng các dạng hoa và thường.
kana-cards|en|basic signs|hiragana:basic characters=46 + katakana:basic characters=46|How many flash cards are needed for the basic modern hiragana and katakana sets together? One per sign in each set, excluding diacritics, combinations and obsolete kana.
hangul|vi|basic letters|Hangul:basic consonants=14 + Hangul:basic vowels=10|Bộ chữ Hangul cơ bản hiện đại có tổng cộng bao nhiêu chữ? Cộng số phụ âm cơ bản và số nguyên âm cơ bản, không tính chữ ghép.
hebrew-arabic|en|letters|Arabic alphabet:basic letters=28 - Hebrew alphabet:letters=22|Compare the conventional Arabic alphabet excluding a separate hamza with the Hebrew alphabet excluding final variants. Give the positive difference in base-letter counts.

[musical-instruments]
concert-piano|en|keys|standard piano:white keys=52 - standard piano:black keys=36|How many more white keys than black keys does a standard full-size modern piano have?
concert-strings|vi|strings|standard violin:strings=4 + standard classical guitar:strings=6|Đàn violin tiêu chuẩn và đàn guitar cổ điển tiêu chuẩn có tổng cộng bao nhiêu dây? Không tính dây dự phòng.
orchestra-harp|en|strings|concert pedal harp:strings=47 - standard cello:strings=4|For standard orchestral instruments, subtract a cello's string count from that of a full-size concert pedal harp.
bluegrass|en|strings|standard mandolin:strings=8 + standard ukulele:strings=4|How many individual strings would be replaced when restringing a conventional paired-course mandolin and a standard ukulele together?
guitar-courses|vi|strings>ratio|standard mandolin:strings=8 / standard violin:strings=4|Số dây riêng lẻ trên mandolin truyền thống gấp mấy lần số dây trên violin tiêu chuẩn? Không tính cặp dây như một dây.

[literary-structure]
homer|en|books|Iliad:books=24 + Odyssey:books=24|If each traditional book of the Iliad and Odyssey has one reading session, how many sessions cover both epics?
dante|vi|cantos|Inferno:cantos=34 - Paradiso:cantos=33|Theo cách chia của Thần khúc, phần Inferno nhiều hơn phần Paradiso bao nhiêu khúc ca? Tính cả khúc mở đầu.
scripture|en|books|Protestant Old Testament:books=39 + New Testament:books=27|For the standard Protestant canon, add the book counts of the Old and New Testaments. Count books, not chapters.
novel-series|en|novels|Chronicles of Narnia:novels=7 - Lord of the Rings:original published volumes=3|Subtract the number of originally published volumes of The Lord of the Rings from the number of novels in The Chronicles of Narnia.
poetic-forms|vi|lines|sonnet:lines=14 + limerick:lines=5|Một bài sonnet chuẩn và một bài limerick đúng thể có tổng cộng bao nhiêu dòng thơ? Không cần chép thơ.

[first-editions]
austen-books|en|year>calendar years|Pride and Prejudice:first published=1813 - Sense and Sensibility:first published=1811|How far apart were the first publication years of Jane Austen's Sense and Sensibility and Pride and Prejudice?
dystopias|vi|year>calendar years|Nineteen Eighty-Four:first publication=1949 - Brave New World:first publication=1932|Lấy năm xuất bản đầu tiên của Nineteen Eighty-Four trừ năm xuất bản đầu tiên của Brave New World. Dùng bản tiếng Anh gốc.
hobbit-lord|en|year>calendar years|The Fellowship of the Ring:first published=1954 - The Hobbit:first published=1937|Find the calendar-year interval between the first UK editions of The Hobbit and The Fellowship of the Ring.
carroll|en|year>calendar years|Through the Looking-Glass:first published=1871 - Alice's Adventures in Wonderland:first published=1865|Compare the years Alice's Adventures in Wonderland and Through the Looking-Glass first appeared in print. Use actual publication years, not title-page dates. Give the positive gap.
science-fiction|vi|year>calendar years|Dune:first book publication=1965 - Foundation:first book publication=1951|So sánh Dune của Frank Herbert với Foundation của Isaac Asimov. Chỉ xét lần đầu ra sách, không dùng năm đăng báo. Tính hiệu dương giữa hai năm.

[classical-music-history]
beethoven-works|en|year>calendar years|Beethoven Ninth Symphony:premiere=1824 - Beethoven Fifth Symphony:premiere=1808|Calculate the gap in calendar years between the first public performances of Beethoven's Fifth and Ninth Symphonies.
composer-generations|vi|year>calendar years|Mozart:birth=1756 - Bach:birth of Johann Sebastian=1685|Tính chênh lệch giữa năm sinh Wolfgang Amadeus Mozart và năm sinh Johann Sebastian Bach.
opera-premieres|en|year>calendar years|La traviata:premiere=1853 - Rigoletto:premiere=1851|For a Verdi timeline, subtract the world premiere year of Rigoletto from the premiere year of La traviata.
tchaikovsky-ballets|vi|year>calendar years|The Nutcracker:first performance=1892 - Swan Lake:first performance=1877|Hai vở ballet Hồ thiên nga và Kẹp hạt dẻ của Tchaikovsky ra mắt lần đầu cách nhau bao nhiêu năm dương lịch?
baroque-milestones|en|year>calendar years|Handel:death=1759 - Bach:death of Johann Sebastian=1750|Find the difference in calendar years between the deaths of George Frideric Handel and Johann Sebastian Bach.

[academy-awards]
titanic|en|nominations|Titanic:Oscar nominations=14 - Titanic:Oscar wins=11|At the Academy Awards for films of 1997, how many of Titanic's nominations did not convert into awards? Subtract wins from nominations.
animated-features|vi|awards|Spirited Away:Academy Awards won=1 + Frozen:Academy Awards won=2|Hai phim hoạt hình Spirited Away và Frozen bản năm 2013 giành tổng cộng bao nhiêu tượng vàng Oscar? Chỉ tính giải thắng, không tính đề cử.
fantasy-trilogy|en|awards|The Return of the King:Oscars won=11 - The Fellowship of the Ring:Oscars won=4|Within Peter Jackson's Lord of the Rings trilogy, how many more Oscars did the last film win than the first?
historical-epics|en|awards|Ben-Hur:1959 film Oscar wins=11 + Gladiator:2000 film Oscar wins=5|A film club is counting the competitive Oscars won by the 1959 Ben-Hur and the 2000 Gladiator. What is the sum?
directing-awards|vi|awards|John Ford:Best Director Oscars=4 - Steven Spielberg:Best Director Oscars=2|Tính đến hết lễ Oscar năm 2024, John Ford hơn Steven Spielberg bao nhiêu giải Đạo diễn xuất sắc nhất? Chỉ tính hạng mục này.

[art-history]
van-gogh|en|year>calendar years|The Starry Night:painted=1889 - The Potato Eaters:painted=1885|Compare the year Van Gogh painted The Potato Eaters with the creation year of The Starry Night at MoMA. Give the calendar-year interval.
impressionism|vi|year>calendar years|first Impressionist exhibition:Paris=1874 - Impression Sunrise:Monet painting date=1872|Lấy năm triển lãm Ấn tượng đầu tiên ở Paris trừ năm đề trên tranh Ấn tượng, mặt trời mọc của Monet.
modern-canvas|en|year>calendar years|Guernica:painted=1937 - Les Demoiselles d'Avignon:painted=1907|How many calendar years separate Picasso's paintings Les Demoiselles d'Avignon and Guernica?
sculpture|en|year>calendar years|Michelangelo David:completed=1504 - Michelangelo David:begun=1501|For Michelangelo's marble David in Florence, subtract the accepted year work began from the completion year.
frida|vi|year>calendar years|Frida Kahlo:death=1954 - Frida Kahlo:birth=1907|Tính hiệu giữa năm mất và năm sinh của họa sĩ Frida Kahlo. Không điều chỉnh theo ngày sinh nhật.

[architecture-heights]
dubai-taipei|en|metres|Burj Khalifa:architectural height=828 - Taipei 101:architectural height=508|By how many metres does the architectural height of the Burj Khalifa exceed that of Taipei 101? Round both published heights to whole metres before subtracting.
petronas|vi|floors|Petronas Twin Towers:floors per tower=88 * Petronas Twin Towers:number of towers=2|Theo số tầng nổi công bố cho mỗi tháp Petronas ở Kuala Lumpur và số tháp trong cụm, tính tổng số tầng nổi của cả cụm.
shanghai-new-york|en|metres|Shanghai Tower:architectural height=632 - One World Trade Center:architectural height=541|For Shanghai Tower and One World Trade Center, round CTBUH architectural heights to metres. Find the positive difference, excluding antenna tips.
observation-towers|en|metres|Tokyo Skytree:height=634 - CN Tower:height=553.33|Subtract the total height of Toronto's CN Tower from Tokyo Skytree's. Use published tip heights in metres to the nearest centimetre.
london-towers|vi|metres|The Shard:height=310 - London Eye:height=135|The Shard cao hơn London Eye bao nhiêu mét? Làm tròn chiều cao tổng thể của mỗi công trình đến mét gần nhất trước khi trừ.

[bridge-engineering]
suspension-records|en|metres|1915 Canakkale Bridge:main span=2023 - Akashi Kaikyo Bridge:main span=1991|Find the difference in main-span lengths between the Çanakkale suspension bridge and the Akashi Kaikyō Bridge. Use as-built metres, not total lengths.
golden-gate-brooklyn|en|feet|Golden Gate Bridge:main span=4200 - Brooklyn Bridge:main span=1596|How much longer in feet is the Golden Gate Bridge's main span than the Brooklyn Bridge's? Round each span to the nearest foot before subtraction, rounding half a foot up.
uk-spans|vi|metres|Humber Bridge:main span=1410 - Severn Bridge:original suspension bridge main span=988|So sánh nhịp chính cầu Humber và cầu treo Severn nguyên thủy ở Anh. Nhịp dài hơn vượt nhịp kia bao nhiêu mét?
sydney-arch|vi|metres|Sydney Harbour Bridge:arch span=503 + New River Gorge Bridge:arch span=518|Tổng chiều dài nhịp vòm chính của cầu cảng Sydney và cầu New River Gorge ở Mỹ là bao nhiêu mét? Làm tròn từng nhịp đến mét.
brooklyn-williamsburg|en|year>calendar years|Williamsburg Bridge:opening=1903 - Brooklyn Bridge:opening=1883|For two East River crossings, calculate how many calendar years passed between opening the Brooklyn Bridge and opening the Williamsburg Bridge.

[rail-and-tunnels]
alpine-tunnels|en|km|Gotthard Base Tunnel:length=57 - Lotschberg Base Tunnel:length=35|Find the lengths of the Gotthard and Lötschberg base rail tunnels in Switzerland. Round each to kilometres and give the difference.
channel-seikan|vi|year>calendar years|Channel Tunnel:opening=1994 - Seikan Tunnel:opening=1988|Tính khoảng cách theo năm dương lịch giữa hai lễ khánh thành đường hầm Seikan và đường hầm eo biển Manche.
shinkansen|en|year>calendar years|Sanyo Shinkansen:first section opening=1972 - Tokaido Shinkansen:opening=1964|Subtract the opening year of the Tokaido Shinkansen from the opening year of the first section of the Sanyo Shinkansen.
rail-gauges|vi|mm|Indian broad gauge:width=1676 - standard railway gauge:width=1435|Khổ đường sắt rộng theo tiêu chuẩn Ấn Độ rộng hơn khổ đường sắt tiêu chuẩn quốc tế bao nhiêu milimét?
metro-era|en|year>calendar years|New York City Subway:original IRT opening=1904 - Paris Metro:opening=1900|Compare when the Paris Métro and the original IRT subway line in New York City opened to passengers. Give the positive year difference.

[aviation]
jumbo-flights|en|year>calendar years|Airbus A380:first flight=2005 - Boeing 747:first flight=1969|Find the maiden flight years of the Boeing 747 and Airbus A380. How far apart were the first flights in calendar years?
concorde-service|vi|year>calendar years|Concorde:last commercial flight=2003 - Concorde:first commercial flight=1976|Lấy năm chuyến bay thương mại cuối của Concorde trừ năm bắt đầu dịch vụ thương mại của loại máy bay này.
runway-designations|en|engines|Airbus A340:engines=4 + Boeing 787:engines=2|If an Airbus A340 and a Boeing 787 each need every main engine inspected, how many main engines are there in total? Exclude auxiliary power units.
first-atlantic|en|year>calendar years|Amelia Earhart:solo transatlantic flight=1932 - Charles Lindbergh:solo transatlantic flight=1927|How many calendar years separated Charles Lindbergh's and Amelia Earhart's first nonstop solo transatlantic flights?
airbus-comparison|vi|metres|Airbus A380:wingspan=79.75 - Airbus A350-900:wingspan=64.75|Lấy sải cánh A380 trừ sải cánh A350-900 theo thông số Airbus công bố bằng mét với hai chữ số thập phân.

[us-city-census]
nyc-la|en|people|New York City:2020 Census population=8804190 - Los Angeles city:2020 Census population=3898747|Using the original US 2020 Census counts for cities proper, how many more residents did New York City have than Los Angeles? Exclude metro areas.
texas-cities|vi|people|Houston city:2020 Census population=2304580 + San Antonio city:2020 Census population=1434625|Cộng dân số trong địa giới thành phố Houston và San Antonio theo kết quả Tổng điều tra dân số Mỹ năm 2020. Không dùng số ước tính hằng năm.
arizona-pennsylvania|en|people|Phoenix city:2020 Census population=1608139 - Philadelphia city:2020 Census population=1603797|In the original 2020 US Census city totals, by how many residents did Phoenix exceed Philadelphia?
california-cities|en|people|San Diego city:2020 Census population=1386932 + San Jose city:2020 Census population=1013240|From 2020 Census city-proper counts, add the populations of San Diego and San Jose, California. Use the original decennial figures.
midwest-dallas|vi|people|Chicago city:2020 Census population=2746388 - Dallas city:2020 Census population=1304379|Theo Tổng điều tra dân số Hoa Kỳ 2020, lấy dân số thành phố Chicago trừ dân số thành phố Dallas. Chỉ tính phạm vi thành phố, không dùng vùng đô thị.

[electoral-college]
pacific-electors|en|electoral votes|California:2024 electoral votes=54 + Oregon:2024 electoral votes=8|How many Electoral College votes were allocated to California and Oregon combined for the 2024 US presidential election?
texas-florida|vi|electoral votes|Texas:2024 electoral votes=40 - Florida:2024 electoral votes=30|Trong bầu cử tổng thống Mỹ 2024, Texas được phân bổ nhiều hơn Florida bao nhiêu phiếu đại cử tri?
electoral-ratio|en|electoral votes>ratio|New York:2024 electoral votes=28 / New Jersey:2024 electoral votes=14|For the 2024 Electoral College, divide New York's allocation by New Jersey's. Use electoral votes, not votes cast by the public.
midwest-electors|vi|electoral votes|Michigan:2024 electoral votes=15 + Wisconsin:2024 electoral votes=10|Tính tổng số phiếu đại cử tri phân bổ cho Michigan và Wisconsin trong kỳ bầu cử tổng thống Mỹ năm 2024.
split-electors|en|electoral votes|Nebraska:2024 electoral votes=5 - Maine:2024 electoral votes=4|In 2024, how many more presidential electors did Nebraska have than Maine? Count each state's full allocation despite district-level splits.

[eu-parliament]
franco-german-seats|en|seats|Germany:2024 European Parliament seats=96 - France:2024 European Parliament seats=81|For the 2024 European Parliament election, calculate the difference between the seats allocated to Germany and France.
iberian-seats|vi|seats|Spain:2024 European Parliament seats=61 + Portugal:2024 European Parliament seats=21|Trong bầu cử Nghị viện châu Âu năm 2024, Tây Ban Nha và Bồ Đào Nha được phân bổ tổng cộng bao nhiêu ghế?
italy-malta|en|seats|Italy:2024 European Parliament seats=76 - Malta:2024 European Parliament seats=6|Subtract Malta's seat allocation from Italy's in the 2024 European Parliament election. Count national seats, not parliamentary groups.
nordic-seats|en|seats|Sweden:2024 European Parliament seats=21 + Finland:2024 European Parliament seats=15|Add the number of MEPs allocated to Sweden and Finland in the 2024 European Parliament elections.
benelux-gap|vi|seats|Netherlands:2024 European Parliament seats=31 - Belgium:2024 European Parliament seats=22|So sánh số ghế Nghị viện châu Âu phân bổ cho Hà Lan và Bỉ trong cuộc bầu cử năm 2024. Tính hiệu dương.

[national-legislatures]
us-congress|en|seats|US House of Representatives:voting seats 2024=435 + US Senate:seats 2024=100|For the US Congress in 2024, add the full number of voting House seats and Senate seats, disregarding vacancies and nonvoting delegates.
australian-chambers|vi|seats|Australian House of Representatives:2022 election seats=151 - Australian Senate:full seats 2022=76|Trong nhiệm kỳ Quốc hội Úc bắt đầu sau bầu cử năm 2022, Hạ viện nhiều hơn Thượng viện bao nhiêu ghế? Tính toàn bộ ghế, không chỉ ghế vừa bầu.
japan-diet|en|seats|Japanese House of Representatives:2024 seats=465 + Japanese House of Councillors:2024 seats=248|What was the combined statutory size of both houses of Japan's National Diet in 2024? Ignore temporarily vacant seats.
italian-reform|en|elected seats>ratio|Italian Chamber of Deputies:2022 elected seats=400 / Italian Senate:2022 elected seats=200|Following the Italian parliamentary reform applied in the 2022 election, divide the number of elected deputies by elected senators. Exclude senators for life.
polish-houses|vi|seats|Poland Sejm:2023 seats=460 - Poland Senate:2023 seats=100|Theo số ghế của mỗi viện trong cuộc bầu cử Quốc hội Ba Lan năm 2023, hạ viện Sejm nhiều hơn thượng viện bao nhiêu ghế?

[administrative-geography]
canada-units|en|jurisdictions|Canada:provinces 2024=10 + Canada:territories 2024=3|In Canada at the end of 2024, how many provinces and territories were there altogether? Find each category separately.
island-prefectures|vi|subdivisions|Japan:prefectures 2024=47 + South Korea:first-level divisions 2024=17|Cuối năm 2024, cộng số đơn vị cấp tỉnh của Nhật Bản với số đơn vị hành chính cấp một của Hàn Quốc, tính cả các thành phố trực thuộc.
austria-germany|en|states|Germany:federal states 2024=16 + Austria:federal states 2024=9|If a 2024 regional forum invited one delegate per German Land and Austrian Bundesland, how many delegates would it invite?
indian-territories|en|jurisdictions|India:states 2024=28 + India:union territories 2024=8|Use India's administrative structure at the end of 2024. Add the number of states and union territories.
swiss-dutch|vi|units|Switzerland:cantons 2024=26 - Netherlands:provinces 2024=12|Theo cơ cấu năm 2024, Thụy Sĩ có nhiều hơn Hà Lan bao nhiêu đơn vị nếu so sánh số bang Thụy Sĩ với số tỉnh Hà Lan?

[flag-design]
stars-and-stripes|en|features|US flag:stars 2024=50 + US flag:stripes 2024=13|For a 2024 US flag illustration, sum the number of stars and the number of horizontal stripes.
southern-cross|vi|stars|Australia flag:stars=6 + New Zealand flag:stars=4|Cờ quốc gia Úc và New Zealand có tổng cộng bao nhiêu ngôi sao? Tính cả ngôi sao ngoài chòm Nam Thập Tự trên cờ Úc.
europe-china|en|stars|European Union flag:stars=12 - China national flag:stars=5|How many more stars are on the European flag than on the national flag of the People's Republic of China? Count small and large stars alike.
flag-points|en|points|Canadian flag:maple leaf points=11 + Australian flag:Commonwealth Star points=7|Add the points of the maple leaf on Canada’s flag to the points on the Commonwealth Star of Australia’s flag. Do not count the Southern Cross.
brazil-us|vi|stars|United States flag:stars 2024=50 + Brazil flag:stars 2024=27|Nếu thêu một lá quốc kỳ Brazil và một lá quốc kỳ Hoa Kỳ theo mẫu năm 2024, cần thêu tổng cộng bao nhiêu ngôi sao?

[founding-members]
un-growth|en|member states|United Nations:members 2024=193 - United Nations:founding members=51|How much larger was UN membership at the end of 2024 than the original founding membership? Exclude observers.
nato-growth|vi|member states|NATO:members after Sweden joined 2024=32 - NATO:founding members=12|Sau khi Thụy Điển gia nhập NATO năm 2024, số thành viên tăng bao nhiêu so với số nước sáng lập? Tính mức tăng tuyệt đối.
asean-growth|en|member states>ratio|ASEAN:members 2023=10 / ASEAN:founding members=5|Divide ASEAN's full membership count at the end of 2023 by its founding membership count. Exclude observers.
europe-coal|vi|members|European Union:members 2024=27 - European Coal and Steel Community:founding countries=6|Số nước thành viên Liên minh châu Âu cuối năm 2024 lớn hơn số nước sáng lập Cộng đồng Than Thép châu Âu bao nhiêu?
opec-founders|en|signatures|OPEC:founding countries=5 + OECD:founding countries=20|Counting one entry per country per organization, how many founding-member entries are there on the original OPEC and OECD lists together? Count the original OECD convention signatories.

[currency-units]
predecimal-sterling|en|shillings/pound,pence/shilling>old pence|predecimal pound:shillings=20 * shilling:old pence=12|Before UK decimalisation, how many old pence made a pound? Calculate it via the number of shillings per pound and pence per shilling.
guinea|vi|shillings/guinea,pence/shilling>old pence|guinea:shillings after 1717=21 * British shilling:old pence=12|Theo quy ước Anh trước thập phân hóa khi guinea đã được cố định theo shilling, tính số penny cũ trong một guinea qua hệ số shilling và penny.
rupee|en|annas/rupee,pice/anna>pice|predecimal Indian rupee:annas=16 * anna:pice=4|Using the pre-decimal Indian currency system, calculate pice per rupee from annas per rupee and pice per anna. Do not confuse pice with pies.
old-farthing|en|pence/shilling,farthings/penny>farthings|British shilling:pence=12 * old penny:farthings=4|How many farthings equalled a British shilling? Multiply pence per shilling by farthings per old penny.
dinar-subunits|vi|subunits>ratio|Kuwaiti dinar:fils=1000 / US dollar:cents=100|So sánh số đơn vị tiền lẻ trong một dinar Kuwait với số cent trong một đô la Mỹ. Chia số fils cho số cent, không dùng tỉ giá.

[packaging-counts]
gross|en|dozens/gross,items/dozen>items|gross:dozens=12 * dozen:items=12|A wholesaler quotes one gross of pencils. Find the number of dozens in a gross and pencils per dozen, then calculate the number of pencils.
ream-quire|vi|sheets>quires|modern paper ream:sheets=500 / modern paper quire:sheets=25|Theo quy cách giấy hiện đại, một ream bằng bao nhiêu quire? Dùng số tờ của mỗi đơn vị hiện đại, không dùng cách tính cổ.
bakers-dozen|en|items|baker's dozen:items=13 + dozen:items=12|A bakery sells one baker's dozen of rolls and one ordinary dozen of bagels. Find both conventional counts and total the items.
jeweller-gross|en|grosses/great gross,items/gross>items|great gross:grosses=12 * gross:items=144|A bead shipment is invoiced as one great gross. Calculate the number of beads using grosses per great gross and units per gross.
roman-count|vi|items>ratio|score:items=20 / pair:items=2|Trong cách đếm tiếng Anh, một score tương đương bao nhiêu pair? Tra số vật ứng với từng từ rồi chia.

[animal-anatomy]
insect-spider|en|legs|adult insect:legs=6 + typical spider:legs=8|Add the normal adult leg counts of one insect and one spider. Exclude antennae and pedipalps.
octopus-squid|vi|appendages|typical squid:total arms and tentacles=10 - octopus:arms=8|Mực ống điển hình có nhiều hơn bạch tuộc bao nhiêu phần phụ quanh miệng? Tính cả tay và xúc tu, không tính vây.
pet-teeth|en|teeth|adult dog:permanent teeth=42 + adult cat:permanent teeth=30|How many permanent teeth are there across a typical adult dog and a typical adult cat with complete dentitions?
horse-and-hen|vi|chromosomes|domestic chicken:diploid chromosomes=78 - horse:diploid chromosomes=64|Lấy số nhiễm sắc thể lưỡng bội của gà nhà trừ số nhiễm sắc thể lưỡng bội của ngựa nhà. Dùng tế bào soma bình thường.
mammal-neck|en|vertebrae|giraffe:cervical vertebrae=7 + human:cervical vertebrae=7|Add the usual numbers of cervical vertebrae in a giraffe and a human. Count only the neck region.

[human-anatomy]
hand-foot|en|bones|adult human hand:bones per hand=27 + adult human foot:bones per foot=26|How many bones are in one adult human hand and one foot together? Use conventional anatomical counts including wrist and ankle bones, excluding variable accessory bones.
milk-teeth|vi|teeth|adult human:permanent teeth with wisdom teeth=32 - child:primary teeth=20|So sánh bộ răng vĩnh viễn đầy đủ kể cả răng khôn với bộ răng sữa đầy đủ của người. Hiệu số răng là bao nhiêu?
vertebrae|en|vertebrae|human thoracic spine:vertebrae=12 + human lumbar spine:vertebrae=5|Add the usual thoracic and lumbar vertebra counts in a human spine. Exclude the sacrum and other regions.
bony-skull|vi|bones|human skull:cranial bones=8 + human skull:facial bones=14|Hộp sọ người trưởng thành theo cách chia giải phẫu chuẩn có tổng cộng bao nhiêu xương sọ não và sọ mặt? Không tính xương con tai giữa.
middle-ear|en|bones/ear,ears>ossicles|middle ear:ossicles per ear=3 * human:ears=2|For a person with normal anatomy, how many middle-ear ossicles are there altogether? Multiply the per-ear count by the number of ears.

[radio-and-television]
digital-video|en|pixels|PAL DVD:full raster lines=576 - NTSC DVD:full raster lines=480|For full-resolution standard-definition DVD video, how many more active picture rows does the PAL raster have than the NTSC raster?
broadcast-lines|vi|lines|PAL System B:total lines=625 - NTSC System M:total lines=525|So sánh toàn bộ số dòng quét mỗi khung hình của hệ PAL B và NTSC M, kể cả phần xóa dọc. Hệ PAL B nhiều hơn bao nhiêu dòng?
us-radio-band|en|MHz|US FM broadcast band:upper edge=108 - US FM broadcast band:lower edge=88|What is the width of the US FM broadcast band in MHz? Subtract the FCC band edges, not the centres of the outermost channels.
colour-depth|vi|bits/channel,channels>bits/pixel|PNG truecolor 8-bit channel option:sample depth=8 * RGB:color channels=3|Với ảnh PNG truecolor RGB không alpha ở độ sâu mẫu thấp nhất chuẩn PNG cho phép, cần bao nhiêu bit mỗi pixel trước nén? Nhân độ sâu mẫu tối thiểu với số kênh màu.
digital-music|en|samples/sec>samples/sec|DVD-Video:minimum LPCM sample rate=48000 - audio CD:sample rate=44100|How many more samples per second per channel does the minimum LPCM sampling rate on DVD-Video use than audio CD? Exclude DVD-Audio.

[nobel-history]
curie-prizes|en|year>calendar years|Marie Curie:Chemistry Nobel=1911 - Marie Curie:Physics Nobel=1903|Calculate the calendar-year gap between Marie Curie's Nobel Prizes in Physics and Chemistry using the official prize years.
pauling|vi|year>calendar years|Linus Pauling:Nobel Peace Prize=1962 - Linus Pauling:Nobel Prize in Chemistry=1954|Lấy năm giải Nobel Hòa bình của Linus Pauling trừ năm giải Nobel Hóa học của ông. Dùng năm chính thức của giải, không dùng năm trao muộn.
literature-nobel|en|year>calendar years|Toni Morrison:Nobel Prize in Literature=1993 - Gabriel Garcia Marquez:Nobel Prize in Literature=1982|How many award years separate Gabriel García Márquez and Toni Morrison on the Nobel literature timeline? Give the difference of the official years.
physics-laureates|en|laureates|Nobel Prize in Physics:2020 laureates=3 + Nobel Prize in Chemistry:2020 laureates=2|How many laureate slots were awarded across the 2020 Nobel Prizes in Physics and Chemistry? Sum the recipient counts for the two prizes.
peace-laureates|vi|laureates|Nobel Peace Prize:2014 laureates=2 + Nobel Peace Prize:2011 laureates=3|Tính tổng số cá nhân giành giải Nobel Hòa bình vào hai năm 2011 và 2014. Chỉ dùng số người của từng năm.

[historical-events]
printing-milestones|en|year>calendar years|Declaration of Independence:adopted=1776 - Magna Carta:first sealed=1215|Using the first sealing of Magna Carta and the adoption of the US Declaration of Independence, calculate the positive gap in calendar years.
vietnam-un|vi|year>calendar years|Vietnam:UN admission=1977 - Vietnam:declaration of independence=1945|Việt Nam gia nhập Liên Hợp Quốc sau năm đọc Tuyên ngôn Độc lập tại Ba Đình bao nhiêu năm? Chỉ xét năm dương lịch.
berlin-wall|en|year>calendar years|Berlin Wall:fall=1989 - Berlin Wall:construction began=1961|Subtract the year construction of the Berlin Wall began from the year its border crossings opened in November.
canals|en|year>calendar years|Panama Canal:opening=1914 - Suez Canal:opening=1869|How many calendar years apart did the original Suez and Panama canals open for navigation? Use their initial openings, not expansions.
independence|vi|year>calendar years|Singapore:independence from Malaysia=1965 - India:independence from Britain=1947|Tính chênh lệch giữa năm Singapore độc lập khỏi Malaysia và năm Ấn Độ độc lập khỏi Anh.
"""

_OPS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}
_OPEN = {
    "en": ("Search the web for both figures.", "Check both facts online.", "Use a web search.",
           "Look up both inputs on the web.", "Use online sources for the two numbers."),
    "vi": ("Tra cứu cả hai số liệu trên web.", "Kiểm tra hai dữ kiện trên mạng.", "Tìm thông tin trên web.",
           "Tra hai dữ kiện trên web.", "Dùng tìm kiếm trên web để lấy hai số liệu."),
}
_CALCULATE = {
    "en": "Use the calculator tool after searching.",
    "vi": "Sau khi tìm kiếm, hãy dùng công cụ máy tính.",
}
_CLOSE = {
    "en": "Cite each input number with [n]. Put just the numeric result on the last line.",
    "vi": "Ghi từng số liệu kèm trích dẫn [n]. Dòng cuối chỉ ghi kết quả bằng số.",
}


def _number(value):
    # Decimal arithmetic keeps the written inputs exact. Only finite decimals occur in this set.
    return int(value) if value == int(value) else float(value)


def _operand(record, unit):
    subject, fact = record.split(":")
    name, literal = fact.split("=")
    return dict(subject=subject, fact=name, value=_number(Decimal(literal)), unit=unit)


def _case(group, line, position):
    slug, lang, dimensions, formula, question = line.split("|")
    left, op, right = _parts(formula)
    units, _, result_unit = dimensions.partition(">")
    first, last = units.split(",") if "," in units else (units, units)
    a, b = _operand(left, first), _operand(right, last)
    value = _OPS[op](Decimal(str(a["value"])), Decimal(str(b["value"])))
    unit = result_unit or units
    expected = dict(value=_number(value), unit=unit, operands=[a, b], op=op)
    # Rotate the calculator requirement across the five prompt styles, twice in each family.
    need_calc = (position - position // 5) % 5 in (0, 3)
    parts = [_OPEN[lang][position % 5], question]
    if need_calc:
        parts.append(_CALCULATE[lang])
    parts.append(_CLOSE[lang])
    facts = " and ".join(f"{o['subject']} ({o['fact']}) = {o['value']} {o['unit']}" for o in (a, b))
    rubric = (f"Verify {facts} against the cited live passages. Use the prompt's conventions. "
              f"{a['value']} {op} {b['value']} = {expected['value']} {unit}. "
              "Cite both inputs with [n] and end with just the numerical result.")
    if need_calc:
        rubric += " Require a successful calculation on these inputs after search."
    return Scenario("hw-" + slug, group, lang, " ".join(parts), expected=expected, rubric=rubric,
                    tools=("calculator",), web=True, check="web",
                    required=("web_search", "calculator") if need_calc else ("web_search",))


def _parts(formula):
    for op in _OPS:
        left, marker, right = formula.partition(" " + op + " ")
        if marker:
            return left, op, right
    raise ValueError("Missing arithmetic operation in " + formula)


def cases():
    """Generate 50 public topic groups, each with five distinct fact pairs."""
    group = None
    count = 0
    for line in _DATA.splitlines():
        if not line:
            continue
        if line.startswith("["):
            group = line[1:-1]
        else:
            yield _case(group, line, count)
            count += 1
