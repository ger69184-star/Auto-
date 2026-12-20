"""
v5.9 📚 Большая встроенная база вещей: бренды → линейки/модели, русские написания, цены б/у, признаки оригинала.

Чистые данные без импортов (их читают config.py, catalog.py и ИИ). Формат — одна строка на бренд:

    Бренд | русские написания через запятую | цена б/у, тыс. ₽ (от-до) | сегмент | модели через «;» | признаки оригинала

* «~» перед брендом — название бренда — обычное слово (Hope, Market, Rains): в распознавание бренда по тексту
  оно само не попадает, только явные написания из второго поля.
* Модель: «Название!» — однозначная, по одному её упоминанию понятно, чей лот («нупси» → The North Face);
  «[рус1/рус2]» — как пишут на Авито/Юле; «{3-9}» — своя цена б/у, тыс. ₽, если отличается от бренда.
* Цены — ориентир «реальная продажа б/у на Авито/Юле, 2025–2026», не розница.
"""

SEGMENTS = {
    "archive": "дизайнерский архив / авангард",
    "lux": "люкс",
    "street": "стритвир",
    "japan": "японские марки",
    "outdoor": "аутдор / техвир",
    "sport": "спорт / кроссовки",
    "shoes": "обувь",
    "heritage": "классика / heritage",
    "denim": "деним / ворквир",
    "contemporary": "контемпорари / премиум",
    "russia": "российские марки",
    "eyewear": "очки",
    "bags": "сумки / аксессуары",
}

CATALOG = r"""
# ─────────────── архив / авангард ───────────────
Rick Owens | рик оуэнс, рик овенс, рик оуенс | 15-90 | archive | Geobasket![геобаскет/геобаскеты]{35-90}; Ramones[рамонес/рамоны]{20-55}; Dunks{40-90}; Kiss Boots{40-90}; Bauhaus Boots{35-80}; Creatch Cargo{20-45}; Stooges Jacket{60-150}; Bela Pants{15-35}; Level Tee{6-14}; Drkshdw Detroit Jeans{15-30}; Mega Bumper{40-80}; Abstract Sneakers{30-60}; Vintage Sneaks{25-55}; Jumbo Lace{35-70}; Memphis Hoodie{18-40} | бирка «Rick Owens / Made in Italy», плотная тяжёлая ткань, фирменные молнии RIRI/Lampo, на обуви — толстая резиновая подошва с отпечатком RO
Rick Owens DRKSHDW | дркшдв, дркшадоу, дарк шэдоу | 7-35 | archive | Detroit Cut[детройт]; Abstract Low; Ramones Low; Jumbo Laces; Pusher Pants; Level Tee; Gimp Hoodie | бирка DRKSHDW, хлопок плотный, made in Italy/Portugal
Maison Margiela | марджела, маржела, марджелла, мэйсон марджела | 12-70 | archive | Tabi![таби]{30-80}; Replica Sneakers[марджела реплика]{15-35}; GAT{15-35}; Future High Top{20-45}; Fusion{25-50}; Glam Slam{40-120}; 5AC Bag{60-150}; Four Stitches{8-25}; Paint Splatter{20-45}; Number Logo Tee{8-18} | четыре белых стежка на спине, белая бирка с цифрами 0–23, обведена цифра линии; Made in Italy
MM6 Maison Margiela | мм6 марджела | 6-25 | archive | Japanese Bag; Six Sneakers; Tote; Oversized Coat | бирка MM6, обведена «6»
Raf Simons | раф симонс, раф саймонс | 20-150 | archive | Ozweego![озвего/озвиго]{15-35}; Response Trail{15-30}; Cylon{15-35}; Bomber Riot{150-500}; Consumed Parka{120-400}; Virginia Creeper{60-200}; Peter Saville Joy Division{60-180}; Antei{20-45}; Orion{15-30}; Disorder Tee{10-25} | бирка Raf Simons с годом коллекции, сезон в коде (AW01, SS02); нашивки ровные
Helmut Lang | хельмут ланг, гельмут ланг | 10-80 | archive | Astro Biker{60-180}; Bondage Jacket{50-150}; Painter Jeans{20-60}; Flak Jacket{60-200}; Reflective Denim{30-80}; Bulletproof Vest{60-200}; Classic Cut Jeans{10-25} | старые вещи — Made in Italy, бирка «Helmut Lang» с маленьким шрифтом, буклет-этикетка с кодом
Yohji Yamamoto | йоджи ямамото, йоджи, ёдзи ямамото | 15-90 | archive | Pour Homme Coat{40-150}; Y's{8-30}; Ground Y{6-20}; Regulation{10-35}; Y-3 Qasa{12-30}; Wide Pants{20-60}; Wool Gabardine Jacket{40-120} | бирка Yohji Yamamoto Pour Homme/Femme, японские составники, шерстяной габардин; вещи из Японии
Comme des Garcons | ком де гарсон, комме де гарсонс, кдг | 8-60 | archive | CDG Play Converse![конверс плей/конверсы с сердечком]{5-12}; Homme Plus{25-120}; Homme Deux{15-50}; Shirt{8-25}; Junya Watanabe{15-80}; Ganryu{10-35}; Black CDG{5-15}; Play Heart Tee{4-9} | японская бирка с размером «S/M/L» и составником на японском; сердце PLAY с глазами — ровная вышивка
Junya Watanabe | джуния ватанабе, джунья ватанабе | 15-80 | archive | Patchwork Jeans{25-60}; Levi's Collab{20-50}; Carhartt Collab{25-60}; The North Face Collab{40-120}; Nike Collab{20-60}; Patchwork Jacket{40-120} | бирка Junya Watanabe Comme des Garcons Man, японский составник
Issey Miyake | иссей мияке, исей мияке | 8-50 | archive | Homme Plisse![хом плиссе/плиссе мияке]{10-35}; Pleats Please![плитс плиз]{10-40}; Bao Bao![бао бао]{15-45}; Me Issey Miyake{5-15}; A-POC{20-70} | плиссировка держит форму, бирка с японским текстом; Bao Bao — треугольники на сетке
Ann Demeulemeester | анн демельмейстер, энн демюльмейстер | 15-70 | archive | Lace-Up Boots{30-80}; Wool Coat{40-120}; Triple Lace Boots{40-90}; Long Shirt{15-35} | бирка Ann Demeulemeester, сделано в Бельгии/Италии, кожа — мягкая растительного дубления
Boris Bidjan Saberi | борис биджан сабери, ббс | 25-150 | archive | 11 by BBS{15-50}; Bamba Boots{60-160}; Object Dyed{40-120}; Horse Leather Jacket{100-300} | бирки BBS с номером модели, ручная окраска, конская кожа
Carol Christian Poell | кароль кристиан поэль, ccp | 40-300 | archive | Drip Rubber{120-400}; Object Dyed Boots{120-350}; Prosthetic Jeans{50-150} | вещи без явных логотипов, бирка CCP, много ручной работы
Guidi | гуиди, гвиди | 40-120 | archive | 988 Back Zip{60-130}; 796Z{60-120}; PL1 Derby{40-90}; 310 Boot{60-120} | лошадиная кожа с неровным окрасом, клеймо GUIDI внутри голенища
Julius | юлиус | 15-60 | archive | Gas Mask Cargo{20-50}; Sarrouel{20-45}; Hooded Jacket{25-70} | бирка JULIUS_7, японское производство
Undercover | андеркавер, андеркавэр | 12-80 | japan | Scab{60-200}; Arts and Crafts{40-150}; Nike Gyakusou{8-25}; Joy Division{25-80}; But Beautiful{40-120}; Chaos Balance{50-150}; Jun Takahashi Tee{8-20} | бирка Undercover / Undercoverism с японским составником, номер коллекции
Number (N)ine | намбер найн, номер найн | 20-120 | japan | Kurt Cobain Mohair{80-300}; Skull Cashmere{60-200}; Touch Me I'm Sick{40-120}; Cross Tee{15-40} | бирка «Number (N)ine» с годом, Made in Japan
Kapital | капитал джинс, kapital denim | 12-60 | japan | Century Denim{25-60}; Smiley Sweater{20-45}; Kountry Bandana{8-20}; Ring Coat{40-100}; Boro{30-90} | японские бирки, боро-латки вручную, деним с ручной обработкой
Visvim | визвим, висвим | 20-120 | japan | FBT![фбт]{25-60}; Christo Sandals{20-45}; Virgil Boots{40-110}; Noragi{40-120}; Social Sculpture{30-80}; Hockney{20-50} | бирки Visvim с японским составником, натуральное крашение индиго
Sacai | сакаи, сакай | 12-70 | japan | Nike LDWaffle![лдвафл/нике сакаи]{20-45}; Nike VaporWaffle{20-45}; Blazer Sacai{15-35}; Hybrid Jacket{30-100}; Pleated Skirt{15-45} | Nike×Sacai — двойные язычки и свуши, бирка Sacai на одежде
Kolor | колор джапан | 12-50 | japan | Hybrid Blazer{25-70}; Adidas Kolor{10-30}; Panelled Knit{15-40} | японская бирка Kolor, сложный крой из разных тканей
Mastermind Japan | мастермайнд, mmj | 15-80 | japan | Skull Hoodie{20-60}; Skull Cardigan{30-90}; World Tee{10-30} | череп с костями вышивка высокого качества, бирка Made in Japan
Hysteric Glamour | хистерик гламур, истерик гламур | 6-40 | japan | Vixen Tee{6-18}; Denim Jacket{20-60}; Pinup Hoodie{10-30} | японская бирка, принты с пинап-девушкой
Needles | нидлс | 10-40 | japan | Track Pants Butterfly![трек пантс нидлс]{12-30}; H.D. Pants{12-30}; Rebuild 7 Cuts{15-40}; Mohair Cardigan{25-60} | вышитая бабочка на бедре, японская бирка Nepenthes
WTAPS | втапс, дабл тапс | 8-35 | japan | Jungle Shirt{12-30}; Modular Jacket{15-45}; Cross Bones Tee{6-15} | бирка WTAPS с японским составником, X-кость
Neighborhood | нейборхуд, нэйборхуд | 6-35 | japan | Savage Denim{15-40}; Moto Jacket{25-80}; Skull Tee{5-12} | японская бирка, череп/крылья
Wacko Maria | вако мария | 10-45 | japan | Hawaiian Shirt{15-40}; Guilty Parties Tee{8-20}; Leopard Shirt{20-50} | шёлк/вискоза, вышивка «Guilty Parties»
Takahiromiyashita TheSoloist | солоист, такахиро миясита | 15-70 | japan | Oversized Jacket{30-80}; Hooded Coat{40-100} | бирка TheSoloist.
Maison Mihara Yasuhiro | михара ясухиро, мисон михара | 10-35 | japan | Peterson{12-30}; Blakey{12-30}; Hank{12-30}; Wayne{12-30}; Original Sole{12-30} | «расплавленная» подошва, японская коробка
Porter Yoshida | портер йошида | 6-30 | bags | Tanker[танкер портер]{8-25}; Heat; Force; Smoky | бирка PORTER Yoshida & Co, Made in Japan
Auralee | аурали | 10-35 | japan | Super Light Wool{15-35}; Baby Cashmere{20-45}; Hard Twist{10-25} | японская бирка, тонкая шерсть
Comoli | комоли | 12-40 | japan | Wool Gabardine{15-40}; Tielocken Coat{30-80}; Linen Shirt{10-25} | японская бирка COMOLI
Engineered Garments | инжиниред гарментс | 8-30 | japan | Bedford Jacket{12-30}; Fatigue Pants{8-20}; Vest{8-20} | бирка Engineered Garments, Made in USA/Japan
Beams | бимс | 4-20 | japan | Beams Plus{8-25}; Ssz{8-25}; Beams Boy | бирка BEAMS
Facetasm | фасетасм | 10-40 | japan | Rib Hoodie; Layered Shirt | японская бирка Facetasm
Children of the Discordance | чилдрен оф дискорданс | 15-50 | japan | Bandana Patchwork{20-50}; Hoodie | японская бирка, пэчворк из бандан
Final Home | файнал хоум | 10-40 | japan | Survival Parka{20-60}; Pocket Coat{20-60} | прозрачный нейлон с карманами по всей куртке
Tornado Mart | торнадо март | 5-25 | japan | Leather Jacket{15-45}; Velour Suit{10-30} | японская бирка Tornado Mart
20471120 | 20471120 | 10-50 | japan | Archive Tee{10-30}; Tote{8-25} | японская бирка 20471120
Momotaro | момотаро | 10-35 | denim | Going To Battle![гоинг ту батл]{15-35}; 0705 Jeans{12-30} | две белые полоски на задних карманах, японский селвидж
Pure Blue Japan | пьюр блю джапан | 10-30 | denim | XX-019{12-30}; Slub Selvedge{10-25} | японский слабовый селвидж, бирка PBJ
Samurai Jeans | самурай джинс | 10-30 | denim | S710XX{12-30}; S5000VX{12-30} | тяжёлый японский селвидж 17–25 oz
Iron Heart | айрон харт | 10-35 | denim | 634S{12-30}; Ultra Heavy Flannel{10-25} | 21 oz селвидж, бирка Iron Heart
Orslow | орслоу | 8-25 | denim | 107 Ivy Fit{8-20}; French Work Jacket{10-25} | японская бирка orSlow
Hender Scheme | хендер схем | 12-40 | shoes | Manual Industrial Products{15-40}; MIP-01{15-40} | натуральная кожа «как у Nike», клеймо Hender Scheme
Suicoke | суикоке, суйкок | 4-12 | shoes | Moto-Cab{5-12}; Depa{5-12}; Kisee{5-12} | клеймо Suicoke на стельке, подошва Vibram
Damir Doma | дамир дома | 10-40 | archive | Wrap Coat{20-60}; Low Crotch Pants{10-30} | бирка Damir Doma
Isaac Sellam | исаак селлам | 30-120 | archive | Leather Jacket{50-150}; Experience Jacket{60-150} | клеймо Isaac Sellam Experience, кожа без подкладки
Label Under Construction | лейбл андер констракшн | 15-50 | archive | Hand Knit Sweater{20-60}; Seamless Tee{10-25} | бирка L.U.C, ручная вязка
Leon Emanuel Blanck | леон эмануэль бланк | 25-100 | archive | Distortion Jacket{40-120}; Forced Pants{30-80} | бирка LEB, ручное крашение
Paul Harnden | пол харнден | 40-200 | archive | Shoemakers Derby{60-200}; Linen Coat{60-250} | ручная работа, без логотипов, бирка Paul Harnden Shoemakers
Geoffrey B. Small | джеффри смолл | 20-100 | archive | Waistcoat{20-60}; Hand Made Coat{40-150} | ручная работа, нумерованная бирка
Uma Wang | ума ванг | 15-60 | archive | Long Dress{20-60}; Linen Coat{25-80} | бирка Uma Wang
Ziggy Chen | зигги чен | 15-60 | archive | Layered Coat{30-80}; Wide Trousers{15-40} | бирка Ziggy Chen
Forme d'Expression | форм д экспрессьон | 20-80 | archive | Boxy Coat{30-90}; Tapered Pants{15-40} | бирка Forme d'Expression
Devoa | девоа | 20-80 | archive | Horse Leather Jacket{40-120}; Long Coat{30-90} | японская бирка DEVOA
Incarnation | инкарнейшн | 25-90 | archive | Horse Leather Jacket{40-120}; Object Dyed Boots{40-100} | бирка Incarnation, конская кожа
Layer-0 | лэйер зеро | 40-150 | archive | Leather Boots{60-180} | клеймо Layer-0
A1923 | а1923 | 30-120 | archive | Leather Boots{50-150}; Derby{40-100} | клеймо A1923, Augusta
Cherevichkiotvichki | черевички, черевичкиотвички | 10-45 | russia | Leather Boots{15-45}; Bag{8-25} | российская ручная работа, клеймо CHEREVICHKIOTVICHKI
Walter Van Beirendonck | вальтер ван бейрендонк | 15-70 | archive | Graphic Knit{20-60}; W&LT{25-80} | бирка W.&L.T. / Walter Van Beirendonck
Dirk Bikkembergs | бикембергс, биккембергс | 4-30 | archive | 90s Boots{15-45}; Football Sneakers{5-15} | старые вещи — Made in Italy, бирка Dirk Bikkembergs
A.F. Vandevorst | вандеворст | 15-50 | archive | Red Cross Jacket{20-60}; Leather Boots{20-50} | красный крестик на вещах, бирка A.F. Vandevorst
Hussein Chalayan | хуссейн чалаян | 15-60 | archive | Airplane Dress{30-120}; Structured Coat{25-80} | бирка Chalayan
Jean Paul Gaultier | жан поль готье, готье | 10-90 | archive | Mesh Top{20-80}; Cyberbaba{30-100}; Tattoo Mesh{20-80}; Femme Coat{25-80}; JPG Jeans{8-25} | бирка Jean Paul Gaultier / Gaultier Jean's, принты-татуировки на сетке
Vivienne Westwood | вивьен вествуд, вивьен вествуд | 6-50 | archive | Orb Necklace{8-25}; Armour Ring{8-25}; Pirate Boots{40-120}; Rocking Horse{40-100}; Squiggle Shirt{20-60}; Anglomania{8-25}; Red Label{10-35} | вышитая «орба», бирка Vivienne Westwood / Gold Label / Red Label
Thierry Mugler | мюглер, тьерри мюглер, мюглер | 15-80 | archive | Power Suit{30-120}; Vintage Blazer{20-80}; Mesh Top{10-30} | бирка Thierry Mugler / Mugler, острые плечи
Claude Montana | клод монтана | 10-60 | archive | Leather Jacket{25-80}; Power Shoulder Coat{20-60} | бирка Montana
Romeo Gigli | ромео джильи | 10-50 | archive | Cocoon Coat{20-60}; Velvet Jacket{15-45} | бирка Romeo Gigli
Gianfranco Ferre | джанфранко ферре, ферре | 5-30 | archive | White Shirt{8-25}; Vintage Blazer{10-30} | бирка Gianfranco Ferré / GFF
Byblos | библос | 4-20 | archive | Vintage Jacket{8-25} | бирка Byblos
Enfants Riches Deprimes | энфантс ричес деприм, erd | 30-150 | archive | Logo Hoodie{40-120}; Distressed Tee{25-70}; Leather Jacket{100-300} | бирка ERD, нумерация тиража, ручные потёртости
Chrome Hearts | хром хартс, хромхартс | 20-200 | archive | Cross Patch Hoodie{50-150}; Horseshoe Tee{20-60}; Cemetery Jeans{60-250}; Forever Ring{30-90}; Matty Boy{40-120}; Eyewear{40-150} | серебро 925 с клеймом CH, фирменные крестики, бирка Made in USA (Hollywood)
Haider Ackermann | хайдер аккерман | 15-70 | archive | Velvet Blazer{30-90}; Silk Bomber{30-80} | бирка Haider Ackermann
Craig Green | крейг грин | 15-60 | archive | Laced Worker Jacket{25-70}; Quilted Jacket{30-80} | шнурки-петли по всему изделию, бирка Craig Green
Kiko Kostadinov | кико костадинов | 12-50 | archive | Asics Gel-Kiril![гель кирил]{12-30}; Asics Gel-Delva{12-30}; Panel Jacket{25-70} | бирка Kiko Kostadinov, сложный крой из панелей
Martine Rose | мартин роуз | 15-60 | archive | Nike Shox Mule![шокс мюль]{15-35}; Football Shirt{15-45}; Oversized Blazer{25-70} | бирка Martine Rose
Vetements | ветмо, ветементс | 15-80 | archive | Polizei Hoodie{30-80}; DHL Tee{25-60}; Champion Collab{20-60}; Total Darkness{20-50}; Logo Hoodie{25-70} | бирка Vetements с цифрами коллекции, вышивка на спине
Y/Project | уай проджект, y project | 12-50 | archive | Evergreen Jeans{15-40}; Wire Collar{20-60}; UGG Collab{20-45} | бирка Y/Project
~GmbH | gmbh berlin | 10-40 | archive | Vinyl Jacket{20-60}; Logo Tee{8-20} | бирка GmbH
032c | 032c | 8-30 | archive | Cosmic Workshop{10-30}; Logo Hoodie{10-30} | бирка 032c
A-Cold-Wall | а колд волл | 6-30 | street | Bracket Hoodie{8-25}; Nike Air Force ACW{15-35} | бирка ACW*, скобки «*»
Alyx 9SM | аликс, 1017 alyx | 10-60 | street | Rollercoaster Buckle Belt![ремень аликс]{10-30}; Nike Alyx{15-40}; Mono Hiking Boots{25-70} | пряжка-«американские горки», бирка 1017 ALYX 9SM
# ─────────────── люкс ───────────────
Prada | прада | 10-120 | lux | Linea Rossa![линия росса/лайнеа росса]{12-45}; Re-Nylon{20-80}; Cloudbust{20-45}; America's Cup![америкас кап]{20-45}; Monolith{40-90}; Saffiano Bag{40-150}; Nylon Backpack{30-80}; Re-Edition 2005{60-150}; Sport 90s{20-60} | треугольник с ровной эмалью, буквы PRADA с «хвостиком» у R, бирка Made in Italy, Linea Rossa — красная полоса
Miu Miu | миу миу, мью мью | 15-120 | lux | Wander Bag{60-150}; Ballet Flats{30-70}; New Balance 530 Miu Miu{60-150}; Logo Cardigan{40-120} | бирка Miu Miu, Made in Italy
Gucci | гуччи, гучи | 12-150 | lux | Ace Sneakers![айс гуччи]{20-45}; Rhyton{25-50}; Horsebit Loafer{30-70}; GG Marmont{50-150}; Jackie{80-200}; Dionysus{60-180}; Screener{25-50}; Tom Ford Era{30-150}; Web Stripe{15-40} | ровный монограммный GG, бирка «Gucci made in Italy» с кодом, у сумок — серийный номер с кожаной биркой
Louis Vuitton | луи виттон, луи витон, лв | 25-250 | lux | Neverfull![неверфул]{60-150}; Speedy[спиди луи]{50-120}; Keepall![кипол/кипалл]{70-180}; Alma{60-150}; Pochette Metis{100-220}; Trainer{40-90}; Damier Ebene{50-150}; Christopher Backpack{120-300} | монограмма симметрична по шву, датакод (до 2021) или чип, швы ровные цвета горчицы
Hermes | гермес, эрмес | 30-1500 | lux | Birkin![биркин]{600-2500}; Kelly[келли гермес]{500-2000}; Evelyne{120-250}; Garden Party{100-200}; Oran Sandals{30-60}; Silk Scarf{15-40}; Clic Clac{30-60}; Herbag{100-200} | ручные седельные швы, клеймо мастера и год, тонкий шрифт HERMES PARIS
Chanel | шанель | 30-800 | lux | Classic Flap[классик флэп]{400-1000}; Boy Bag{250-600}; 2.55{350-900}; Slingbacks{60-120}; Ballet Flats{40-80}; Tweed Jacket{100-400} | сквозная серийная наклейка/чип, перекрывающиеся СС: правая C поверх левой сверху
Dior | диор | 15-300 | lux | B23![б23]{50-100}; B22{50-100}; Saddle Bag[седло диор/сэддл диор]{120-300}; Book Tote{120-250}; Oblique{30-120}; Dior Homme Hedi{30-150}; Lady Dior{250-600}; Navy Bomber{80-200} | бирка Dior/Christian Dior Paris, монограмма Oblique ровная, у Hedi-эпохи — Made in Italy, узкий крой
Saint Laurent | сен лоран, ив сен лоран, йсл, ysl | 12-150 | lux | Wyatt Boots![вайатт]{40-90}; Teddy Jacket{50-150}; L01 Biker{120-350}; Court Classic{20-45}; Kate Bag{60-150}; Loulou{70-160}; Hedi Skinny Jeans{15-40} | бирка «Saint Laurent Paris» (с 2012), кожа на байкерах тонкая, молнии Riri
Celine | селин | 15-150 | lux | Triomphe{80-200}; Luggage{80-180}; Hedi Slimane Jeans{20-50}; Teddy Jacket{60-150}; Phoebe Philo Era{40-150} | бирка «Celine Paris», у Phoebe — «Céline» с аксаном
Balenciaga | баленсиага, баленсияга, баленсиаго | 15-150 | lux | Triple S![трипл с/трипл эс]{25-60}; Speed Trainer![спид трейнер]{20-40}; Track{25-60}; 3XL{40-90}; Defender{40-90}; City Bag{60-150}; Le Cagole{80-180}; Runner{30-70}; Hourglass{80-200}; Campaign Hoodie{30-80} | бирка Balenciaga с QR (с 2018) — проверять, на кроссовках размер вышит на мыске, у Triple S — бирка «Made in China/Italy» по сезону
Bottega Veneta | боттега венета, ботега венета | 20-200 | lux | Intrecciato![интречато]{60-200}; Pouch{80-200}; Cassette{100-220}; Puddle Boots{30-70}; Tire Boots{50-120}; Lido{40-90} | плетёная кожа intrecciato без клея, внутри — тиснение «Bottega Veneta Made in Italy» и серийник
Loewe | лоеве, лоэве, лоэве | 15-200 | lux | Puzzle Bag![пазл лоеве]{100-250}; Hammock{100-220}; Anagram{20-80}; Flamenco{90-200}; Ballet Runner{30-60} | анаграмма вытиснена ровно, бирка Loewe Madrid
Valentino | валентино | 12-120 | lux | Rockstud![рокстад]{30-80}; Open Sneaker{20-45}; VLTN{15-40}; Garavani Bag{50-150} | пирамидки Rockstud ровные, тиснение Valentino Garavani
Givenchy | живанши, живанши | 12-100 | lux | Rottweiler Tee{20-60}; Shark Lock{30-70}; Antigona{80-180}; Tisci Era{20-80}; 4G{30-90} | бирка Givenchy Paris, принты Тиши — ровная печать
Alexander McQueen | александр маккуин, маккуин, макквин | 10-120 | lux | Oversized Sneaker![оверсайз маккуин]{12-30}; Skull Scarf{10-25}; Tread Slick{20-45}; Archive Bumster{60-200} | на кроссовках — номер серии на язычке, задник с вставкой, бирка «Made in Italy»
Burberry | барберри, бёрберри, барбери | 8-80 | lux | Kensington Trench[кенсингтон]{40-100}; Sandringham Trench{40-100}; Nova Check{8-30}; Vintage Check Scarf{8-20}; Prorsum{30-120}; Harrington{20-50} | клетка совпадает по швам, бирка с кодом «Made in England» у тренчей, двойная строчка
Fendi | фенди | 15-150 | lux | Baguette[багет фенди]{80-200}; Peekaboo{120-300}; Zucca{20-60}; FF Logo{20-80}; Fendi First{100-250} | монограмма Zucca симметрична, голограмма/серийник внутри
Versace | версаче, версачи | 8-80 | lux | Medusa{10-40}; Barocco{15-60}; Chain Reaction{25-60}; Gianni Versace Vintage{30-150}; Versus{8-25} | голова Медузы чёткая, бирка Versace Made in Italy, у винтажа — Gianni Versace Couture
Dolce & Gabbana | дольче габбана, дольче | 8-80 | lux | Portofino{20-45}; Sicily Bag{60-150}; Vintage 90s{20-80}; Daymaster{20-45} | бирка D&G / Dolce&Gabbana, у винтажа — плотная ткань, Made in Italy
Balmain | бальман, балмейн | 10-80 | lux | Biker Jeans{20-60}; Military Blazer{40-120}; B-Bold{15-35} | пуговицы с гравировкой Balmain, бирка Paris
Tom Ford | том форд | 12-100 | lux | Velvet Blazer{40-120}; Warwick Boots{30-70}; Eyewear{12-30} | бирка Tom Ford Made in Italy, у очков — «T» на дужке
Thom Browne | том браун, том броун | 15-100 | lux | 4-Bar Cardigan[4 полоски]{25-70}; Grosgrain Stripe{20-60}; Hector Bag{60-150}; Longwing Brogues{30-70} | четыре полоски на рукаве, триколор-петелька, бирка Thom Browne New York
Moncler | монклер, монклер, монклэр | 20-150 | lux | Maya[майя монклер]{40-100}; Montgenevre{50-120}; Grenoble{40-120}; Genius{40-150}; Karakorum{30-80}; Vintage Moncler{15-50} | NFC-бирка/QR-код (с 2017), голограмма с номером, логотип-петушок вышит ровно, пух плотно набит
Loro Piana | лоро пиана | 30-200 | lux | Open Walk![опен волк]{40-90}; Summer Walk{30-70}; Cashmere Jumper{40-120}; Storm System{60-200} | бирка Loro Piana с составом, кашемир очень мягкий
Brunello Cucinelli | брунелло кучинелли, кучинелли | 25-150 | lux | Cashmere Knit{40-120}; Monili Chain{40-120}; Down Vest{50-120} | бирка Brunello Cucinelli Made in Italy, бусины Monili
Kiton | китон | 40-300 | lux | Blazer{80-300}; Cashmere Coat{120-400} | ручные петли, бирка Kiton Napoli
Brioni | бриони | 30-200 | lux | Suit{60-250}; Blazer{50-180} | бирка Brioni Roma с номером
Zegna | зегна, эрменеджильдо зегна | 10-100 | lux | Triple Stitch![трипл стич]{20-45}; Trofeo Wool{25-80}; Couture{40-150} | бирка Ermenegildo Zegna / Zegna, ткань Trofeo
Berluti | берлюти, берлути | 40-200 | lux | Alessandro{60-200}; Playtime{40-90}; Scritto{60-200} | патина Venezia ручная, надписи Scritto
John Lobb | джон лобб | 40-180 | shoes | City II{60-150}; William{60-180}; Lopez{60-150} | клеймо John Lobb Paris, номер колодки
Edward Green | эдвард грин | 40-150 | shoes | Chelsea{60-150}; Dover{60-150} | ручная работа Northampton, номер колодки 202/82
Christian Louboutin | лубутен, кристиан лубутен, лабутены, лабутены | 15-120 | lux | So Kate![со кейт]{25-60}; Pigalle{25-60}; Louis Spikes{25-60}; Seavaste{20-45}; Red Sole{20-60} | красная лакированная подошва, стелька с надписью Paris, ровный пошив
Jimmy Choo | джимми чу | 10-60 | lux | Romy{15-40}; Bon Bon Bag{30-80} | стелька Jimmy Choo London, серийник
Manolo Blahnik | маноло бланик | 15-70 | lux | Hangisi![хангиси]{30-70}; BB Pumps{20-50} | стелька Manolo Blahnik, пряжка Hangisi со стразами
Gianvito Rossi | джанвито росси | 15-60 | lux | Gianvito 105{20-50}; Plexi{20-45} | стелька Gianvito Rossi
Roger Vivier | роже вивье | 15-80 | lux | Belle Vivier{25-60}; Viv Choc{25-60} | квадратная пряжка, стелька Roger Vivier
Salvatore Ferragamo | феррагамо, сальваторе феррагамо | 8-60 | lux | Vara Pumps![вара феррагамо]{15-40}; Gancini{15-40} | бантик Vara с металлической пластиной, клеймо Ferragamo
Chloe | хлоя, хлое | 12-100 | lux | Drew Bag{40-100}; Faye{40-100}; Paddington{30-80}; Susanna Boots{30-60}; Woody{20-50} | бирка Chloé Paris, серийник на внутренней коже
Stella McCartney | стелла маккартни | 10-60 | lux | Falabella![фалабелла]{30-80}; Elyse Platform{15-35} | цепочка Falabella, эко-кожа, бирка Stella McCartney
Alaia | алайя, азедин алайя | 20-120 | lux | Le Coeur Bag{60-150}; Knit Dress{30-90}; Mesh Flats{30-70} | бирка Alaïa Paris, плотный трикотаж
Paco Rabanne | пако рабан | 10-60 | lux | Chainmail Dress{30-100}; 1969 Bag{30-80} | металлическая кольчуга, бирка Paco Rabanne
Max Mara | макс мара, максмара | 10-80 | lux | 101801 Coat![101801/101801 пальто]{40-100}; Teddy Bear Coat[тедди]{50-120}; Manuela{40-90}; Weekend Max Mara{6-20} | бирка Max Mara с номером модели 101801, ткань верблюжья шерсть
Emilio Pucci | эмилио пуччи | 10-50 | lux | Silk Print Dress{20-60}; Scarf{8-20} | подпись «Emilio» в принте
Missoni | миссони | 8-40 | lux | Zigzag Knit{15-45} | зигзаг-вязка, бирка Missoni
Etro | этро | 6-35 | lux | Paisley Shirt{10-30} | пейсли, бирка Etro Milano
Marni | марни | 10-50 | lux | Trunk Bag{30-80}; Fussbett Sandals{15-35}; Mohair Cardigan{20-50} | бирка Marni Made in Italy
Jil Sander | джил сандер, жиль сандер | 10-60 | lux | Tangle Bag{30-80}; Raf Era{20-80}; Wool Coat{30-100} | бирка Jil Sander, минимализм без логотипов
Lanvin | ланвин, ланван | 10-60 | lux | Curb Sneakers![кёрб/кёрб ланвин]{15-35}; Cap Toe{15-35}; Alber Elbaz Era{20-80} | бирка Lanvin Paris, у Curb — толстые шнурки
Golden Goose | голден гус, гг | 10-35 | lux | Superstar[суперстар голден гус]{12-30}; Ball Star{12-30}; Hi Star{12-30} | «состаренные» кроссовки, номер на заднике, коробка с пыльником
Common Projects | коммон проджектс, коммон прожектс | 10-30 | shoes | Achilles Low![ахиллес коммон]{12-30}; Achilles Mid{12-30}; BBall{12-30} | золотые цифры (артикул/размер) на заднике, Made in Italy
Philippe Model | филипп модель | 6-20 | shoes | Tropez{8-18}; Paris X{8-18} | шеврон на заднике, Made in Italy
Hogan | хоган | 5-20 | shoes | Interactive{6-18}; H-Rebel{6-18} | буква H на боку, Made in Italy
Tod's | тодс | 8-35 | shoes | Gommino![гоммино]{12-30}; Double T{15-35} | пупырчатая подошва-«гоммино», тиснение Tod's
Santoni | сантони | 15-60 | shoes | Double Buckle{25-60}; Sneakers{15-35} | патина ручная, клеймо Santoni
Bally | балли | 6-40 | shoes | Scribe{20-50}; Champion Sneakers{10-25} | клеймо Bally Switzerland
# ─────────────── стритвир ───────────────
Supreme | суприм, суприм | 6-60 | street | Box Logo![бокс лого/боксе лого]{20-80}; North Face Supreme{30-120}; Stone Island Supreme{40-150}; Nike Supreme{15-50}; Arc Logo{15-40}; Small Box Tee{5-12}; Shoulder Bag{6-15}; Bandana Box Logo{25-60} | вышивка Box Logo плотная, буквы не касаются краёв, бирка Made in Canada/USA, у футболок — Fruit of the Loom (старые) / Hanes
Palace | палас, пэлас | 5-30 | street | Tri-Ferg![три ферг/трайферг]{8-25}; Adidas Palace{10-30}; Gore-Tex Shell{15-45} | треугольник Tri-Ferg, бирка Palace Skateboards
Stussy | стусси, стюсси, стасси | 4-20 | street | 8 Ball{6-15}; World Tour{5-12}; Stock Logo{4-10}; Nike Stussy{15-40}; Vintage 90s{8-25} | подпись Stussy, старые — Made in USA
BAPE | бейп, бэйп, бап, а бейзин эйп | 6-50 | street | Shark Hoodie[шарк худи/худи с акулой]{20-60}; Bapesta![бейпста]{15-40}; ABC Camo{10-30}; College Tee{5-12}; Baby Milo{5-15} | молния YKK с лого на бегунке, принт акулы с WGM, бирка Bape с голограммой (новые)
Kith | кит, кис | 6-30 | street | Box Logo Hoodie{10-30}; Asics Kith{15-40} | бирка Kith с Just Us
Noah | ноа | 6-25 | street | Core Logo{6-15}; Rugby{10-25} | бирка Noah NYC с крестом
Aime Leon Dore | эйме леон дор, але | 8-35 | street | New Balance 550 ALD{12-35}; Unisphere Hoodie{12-30}; Porsche Collab{20-60} | бирка Aimé Leon Dore, ровная вышивка
Fear of God | фир оф год, фог | 10-60 | street | Seventh Collection{20-60}; Nike Air FOG{20-60}; California{15-35}; Essentials{5-15} | бирка Fear of God / FOG, у Essentials — резиновый лого на груди
Fear of God Essentials | эссеншелс, эссеншиалс | 4-15 | street | Essentials Hoodie![худи эссеншелс]{5-15}; Sweatpants{4-12}; Tee{3-8} | резиновая надпись ESSENTIALS, бирка с QR-кодом (с 2021)
Off-White | офф вайт, офвайт, оф вайт | 8-50 | street | Diagonal Arrows{10-30}; Industrial Belt![ремень офф вайт]{8-20}; The Ten{40-150}; Out of Office{15-35}; Odsy{15-35} | бирка Off-White c/o Virgil Abloh, зип-тег на кроссовках
Palm Angels | палм энджелс | 8-40 | street | Track Jacket{15-40}; Bear Hoodie{12-30} | бирка Palm Angels Made in Italy
Amiri | амири | 15-80 | street | MX1 Jeans{25-70}; Skel Top{20-45}; Bandana Jeans{25-70} | бирка Amiri Made in USA, ручные рваности
Rhude | руд, рюд | 8-35 | street | Racing Tee{8-20}; Traxedo{20-50} | бирка Rhude
Represent | репрезент | 6-30 | street | Owners Club{8-20}; Destroyer Jeans{12-30} | бирка Represent Clo
Cole Buxton | коул бакстон | 6-25 | street | Warm Up Hoodie{10-25} | бирка Cole Buxton
Corteiz | кортейз | 5-30 | street | Alcatraz{8-25}; Cargo Pants{8-25}; Nike Air Max 95 Corteiz{20-50} | бирка Corteiz RTW
Trapstar | трэпстар, трапстар | 5-25 | street | Shooters Jacket{12-30}; Irongate{8-20} | бирка Trapstar London
Sp5der | спайдер 555, спайдер худи | 6-30 | street | Web Hoodie![худи спайдер]{8-30} | пухлая печать паутины, бирка Sp5der с номером 555
Hellstar | хеллстар | 6-25 | street | Studios Hoodie{8-25} | бирка Hellstar
Broken Planet | брокен планет | 5-20 | street | Planet Hoodie{6-20} | бирка Broken Planet Market
Gallery Dept. | гэллери депт, галери депт | 10-60 | street | Painted Flare{25-70}; Logo Tee{8-25} | ручная краска, бирка Gallery Dept.
Denim Tears | деним тирс | 10-40 | street | Cotton Wreath{15-40}; Levi's 501 Denim Tears{20-50} | венок из хлопка, бирка Denim Tears
Eric Emanuel | эрик эмануэль | 5-20 | street | EE Basic Short{6-15} | бирка EE
Ksubi | ксуби | 6-25 | denim | Chitch Jeans{8-25}; Van Winkle{8-25} | крестик на заднем кармане, бирка Ksubi
Purple Brand | пёрпл брэнд | 8-30 | denim | P001 Jeans{10-30} | бирка Purple Brand
Heron Preston | херон престон | 6-25 | street | CTNMB{8-20}; Style Hoodie{8-20} | бирка Heron Preston
Marcelo Burlon | марсело бурлон | 5-20 | street | Wings Tee{5-12} | бирка Marcelo Burlon County of Milan
Billionaire Boys Club | ббк, биллионер бойз клаб | 4-20 | street | Astronaut Hoodie{6-18}; Ice Cream{5-15} | бирка BBC с астронавтом
Human Made | хьюман мейд | 5-25 | street | Heart Tee{5-12}; Duck Hoodie{10-25} | бирка Human Made с сердцем
Brain Dead | брейн дед | 5-20 | street | Logo Head Tee{5-12} | бирка Brain Dead
Fucking Awesome | факинг авесом | 4-15 | street | Seduction of the World{5-12} | бирка FA
~Hockey | хоккей скейтборд | 4-12 | street | Hockey Skateboards Tee{4-10} | бирка Hockey
Pop Trading Company | поп трейдинг | 4-15 | street | Pop Logo Tee{4-10} | бирка Pop Trading Company
Polar Skate Co. | полар скейт | 4-15 | street | Big Boy Jeans![биг бой полар]{6-15}; 93! Denim{6-15} | бирка Polar Skate Co.
HUF | хаф | 3-12 | street | Plantlife{4-10} | бирка HUF
Obey | обей, обэй | 2-8 | street | Icon Face{3-6} | бирка Obey
Carhartt WIP | кархарт вип, кархартт вип | 4-15 | denim | Detroit Jacket![детройт кархарт]{10-25}; Michigan Coat{10-25}; Single Knee Pants{5-12}; Chase Hoodie{4-10}; Active Jacket{8-20} | ромбик WIP с буквой C, бирка Carhartt WIP Work in Progress
Carhartt | кархарт, кархартт | 4-20 | denim | Detroit Jacket{10-25}; Active Jacket{8-20}; Double Knee{6-15}; Chore Coat{8-20}; J97 Jacket{10-25}; Duck Bib{8-20} | бирка Carhartt USA, утяжелённый «дак» (duck canvas)
Dickies | дикис, дикиз | 2-8 | denim | 874 Work Pant![874]{3-7}; Eisenhower Jacket{4-10} | бирка Dickies
Stan Ray | стэн рэй | 3-10 | denim | Fat Pant{4-10}; Painter{4-10} | бирка Stan Ray Made in USA
Levi's | левис, левайс, ливайс | 2-20 | denim | 501![501]{3-10}; 501 Big E{15-60}; Type III Trucker{6-20}; LVC{10-30}; Made & Crafted{6-20}; 505{3-8}; Silvertab{4-12} | красный ярлычок с маленькой «e» после 1971, у Big E — заглавная E, номер завода на пуговице
Wrangler | вранглер, ренглер | 2-10 | denim | 11MWZ{4-12}; Blue Bell{8-30} | бирка Wrangler
Lee | ли джинс | 2-8 | denim | 101 Rider{4-12}; Storm Rider{8-30} | бирка Lee
Edwin | эдвин | 3-12 | denim | ED-55{5-12}; ED-80{5-12} | бирка Edwin Japan
Nudie Jeans | нуди джинс | 3-10 | denim | Grim Tim{4-10}; Lean Dean{4-10} | бирка Nudie Jeans Co
Evisu | эвису, эвису | 5-30 | denim | Daicock Jeans{10-30}; Gull Print{8-25} | расписная «чайка» на кармане, бирка Evisu Japan
True Religion | тру релиджн | 4-15 | denim | Ricky{5-15}; Big T{5-15} | подкова на кармане, толстая нить
Diesel | дизель | 3-15 | denim | Krooley{4-10}; Zatiny{4-10}; 1DR Bag{15-40}; Vintage 2000s{5-20} | бирка Diesel, D-лого
G-Star Raw | джи стар, g star | 2-8 | denim | Elwood![элвуд]{4-10}; 3301{3-8} | бирка G-Star Raw
# ─────────────── аутдор / техвир ───────────────
Arc'teryx | арктерикс, артерикс, арктерикс, арк | 12-80 | outdoor | Beta AR![бета ар]{30-70}; Alpha SV![альфа св]{40-90}; Beta LT{25-55}; Atom LT![атом лт]{12-30}; Atom Hoody{12-30}; Cerium{20-45}; Gamma{15-35}; Squamish{12-25}; Mantis{4-10}; Theta AR{40-100}; Leaf{30-80}; Covert Cardigan{10-25}; Zeta SL{20-45} | птичка-археоптерикс вышита/спаяна ровно, бирка с моделью и CBOT/RN 113331, проклеенные швы GORE-TEX
Arc'teryx Veilance | вейланс, вейлэнс | 30-150 | outdoor | Monitor Coat{60-180}; Field Jacket{50-150}; Partition{40-120} | лого Veilance, минимализм, проклеенные швы
The North Face | норт фейс, зе норт фейс, тнф, норс фейс | 6-50 | outdoor | Nuptse![нупси/нуптсе/нупце/нюпси]{12-30}; Himalayan[гималаян]{20-60}; Denali Fleece[денали]{6-15}; Mountain Light{12-30}; Steep Tech{25-80}; Purple Label{10-30}; 1996 Retro Nuptse{15-35}; Baltoro{20-60}; Summit Series{15-45}; McMurdo{15-35}; Gotham{10-25} | вышитый лого с ровными буквами, бирка с RN 61661 / CA 30516, на пуховиках — голографическая бирка
Patagonia | патагония | 4-25 | outdoor | Retro-X![ретро икс]{8-20}; Synchilla Snap-T![снап т]{5-12}; Better Sweater{4-10}; Torrentshell{6-15}; Nano Puff{6-15}; Baggies{3-8}; Down Sweater{8-18}; Vintage Pile{8-25} | бирка с горами Фитц-Рой, RN 51884, старые — Made in USA
Salomon | саломон, соломон | 5-20 | outdoor | XT-6![хт 6/xt6]{10-22}; XT-4{8-18}; Speedcross![спидкросс]{5-12}; ACS Pro{10-22}; XA Pro 3D{6-14}; S/Lab{10-25}; RX Moc{5-12} | шнурки Quicklace со стопором, логотип-ромб, Made in Vietnam/China — норма
Goldwin | голдвин | 8-35 | outdoor | Pertex Jacket{12-30}; Gore-Tex Shell{20-60} | бирка Goldwin Japan
And Wander | энд вандер | 8-35 | outdoor | Pertex Shield{15-35}; Trek Pants{8-20} | бирка and wander, японский составник
Snow Peak | сноу пик | 6-30 | outdoor | Takibi Jacket{10-30}; Fire Resistant{10-30} | бирка Snow Peak
Montbell | монбелл, монбел | 4-15 | outdoor | Plasma 1000{8-20}; Superior Down{5-12} | бирка mont-bell
Nanga | нанга | 8-35 | outdoor | Aurora Down{15-40}; Mountain Belay Coat{20-50} | бирка NANGA Japan
Descente | десенте | 6-40 | outdoor | Allterrain Mizusawa![мизусава]{25-70}; Ski Jacket{8-25} | бирка Descente Allterrain, бесшовная проклейка
Phenix | феникс лыжный | 3-12 | outdoor | Ski Suit{5-15}; Norway Team{4-12} | бирка Phenix Japan
Rab | раб, рэб | 5-25 | outdoor | Neutrino{12-30}; Microlight{8-18}; Kinetic{8-18} | бирка Rab, пух с сертификатом
Mammut | маммут, мамут | 5-25 | outdoor | Nordwand{20-50}; Ayako{6-15}; Eiger Extreme{20-50} | бирка Mammut Switzerland, мамонт
Ortovox | ортовокс | 5-20 | outdoor | Swisswool Piz Boe{8-20}; Merino Hoody{5-12} | бирка Ortovox, мериносовая шерсть
Dynafit | динафит | 4-15 | outdoor | Speed Jacket{6-15}; Mezzalama{6-15} | бирка Dynafit, снежный барс
Mountain Equipment | маунтин эквипмент | 5-20 | outdoor | Lightline{8-18}; Annapurna{15-35} | бирка Mountain Equipment
Fjallraven | фьялравен, фьелравен | 3-15 | outdoor | Kanken![канкен]{3-8}; Greenland Jacket{6-15}; Keb Trousers{8-18}; Vidda Pro{5-12}; Expedition Down{15-40} | лиса на бирке, ткань G-1000, бирка Fjällräven Sweden
Klattermusen | клаттермусен, клеттермусен | 10-50 | outdoor | Brage{20-50}; Allgron{25-60}; Einride{15-40} | бирка Klättermusen с муравьём
Norrona | норрона | 8-35 | outdoor | Lofoten{15-40}; Falketind{12-30}; Trollveggen{20-50} | бирка Norrøna Norway
Haglofs | хаглофс, хогльофс | 4-15 | outdoor | Spitz{8-20}; L.I.M{5-12} | бирка Haglöfs
Houdini | худини | 6-25 | outdoor | Power Houdi![пауэр худи]{6-15}; Mono Air{8-18} | бирка Houdini Sportswear
Bergans | бергенс, берганс | 4-15 | outdoor | Svalbard{8-20}; Senja{8-20} | бирка Bergans of Norway
Didriksons | дидриксонс | 3-10 | outdoor | Sea Jacket{4-10} | бирка Didriksons
66 North | 66 норс, 66 северная | 8-40 | outdoor | Jokla Parka{20-50}; Snaefell{15-40} | бирка 66°North Iceland
Canada Goose | канада гусь, канада гуз, канада гус | 25-120 | outdoor | Expedition Parka{50-120}; Chilliwack![чилливак]{40-90}; Wyndham{40-90}; Langford{40-90}; Chateau{40-90}; Crofton{20-45}; Black Label{50-120} | голограмма с гусем и номером (с 2013), бирка-патч «Arctic Program» с ровными буквами, у пушнины — койот
Nobis | нобис | 15-50 | outdoor | Yatesy{20-50}; Kato{20-50} | бирка Nobis
Mackage | макейдж, макадж | 15-60 | outdoor | Edward{25-60}; Mona{25-60} | кожаные вставки, бирка Mackage
Moose Knuckles | мус наклс, мус наклз | 15-50 | outdoor | Ballistic Bomber{20-50}; Stirling{20-50} | бирка Moose Knuckles с QR-кодом
Parajumpers | параджамперс | 15-50 | outdoor | Right Hand[райт хэнд]{20-50}; Gobi{15-35}; Kodiak{20-50} | бирка с QR-проверкой, лого на рукаве
Pyrenex | пиренекс | 8-35 | outdoor | Mytic{12-30}; Spoutnic{10-25} | бирка Pyrenex France
Duvetica | дуветика | 8-30 | outdoor | Dionisio{10-30} | бирка Duvetica
Tatras | татрас | 15-50 | outdoor | Domiziano{20-50} | бирка Tatras Italy
Herno | херно, эрно | 15-70 | outdoor | Laminar[ламинар]{25-70}; Resort{15-45} | бирка Herno Made in Italy
Aspesi | аспези | 8-30 | outdoor | Minifield{12-30} | бирка Aspesi
Ten C | тен си | 20-80 | outdoor | Anorak{30-80}; Deck Jacket{30-80} | ткань OJJ, бирка TEN c
Stone Island | стон айленд, стоун айленд, стоник, стонайленд | 8-60 | outdoor | Shadow Project![шадоу проджект/шедоу]{25-80}; Ghost Piece![гост пис]{25-70}; Crinkle Reps{15-40}; Membrana TC{15-45}; Ice Jacket{20-60}; Heat Reactive{25-70}; Soft Shell-R{12-30}; Nylon Metal{20-60}; Garment Dyed Crewneck{8-20}; Marina{15-45}; Hollowcore{25-70}; Reflective{25-80}; Old Dye{10-25} | патч-компас на пуговицах (2 пуговицы), бирка с голограммой и «CERTILOGO»-кодом, у старых — зелёные/жёлтые бирки внутри
C.P. Company | си пи компани, сипи компани, cp компани | 6-45 | outdoor | Goggle Jacket![гоггл/очки на капюшоне]{20-50}; Lens Hoodie{8-20}; Mille Miglia{20-60}; Explorer{15-40}; 50 Fili{10-30}; Chrome-R{12-30}; Pro-Tek{12-30} | линзы на капюшоне/рукаве — с гравировкой C.P., бирка с голограммой и номером
Massimo Osti | массимо ости | 15-80 | outdoor | Osti Archive{20-80} | старые бирки Massimo Osti Production
Belstaff | белстафф, белстаф | 8-45 | outdoor | Trialmaster![триалмастер]{15-45}; Roadmaster{15-45}; Racemaster{15-40} | вощёный хлопок, нашивка Phoenix, бирка Belstaff
Barbour | барбур, барбор | 6-30 | heritage | Bedale![бидейл/бедейл]{10-25}; Beaufort![бофорт]{10-25}; Border{10-25}; International{12-30}; Transport{10-25}; Spey{8-20}; Gold Standard{20-50} | вощёный хлопок, королевские гербы (Royal Warrants) на бирке, вельветовый воротник
Alpha Industries | альфа индастриз | 4-15 | heritage | MA-1[ма-1]{5-15}; N-3B![аляска альфа]{8-20}; M-65{6-15} | оранжевая подкладка у MA-1, бирка Alpha Industries
Schott | шотт, скотт кожанка | 10-45 | heritage | Perfecto 618![перфекто]{25-60}; 613 One Star{25-60}; NYC Peacoat{8-20} | бирка Schott NYC Made in USA, кожа толстая
Nigel Cabourn | найджел кейборн | 12-50 | heritage | Cameraman Jacket{20-50}; Everest Parka{30-80} | бирка Nigel Cabourn Authentic
Filson | филсон | 8-40 | heritage | Mackinaw Cruiser{15-40}; Tin Cloth{12-30}; Duffle{12-30} | бирка C.C. Filson Seattle, Made in USA
Pendleton | пендлтон | 3-15 | heritage | Board Shirt{4-12}; Wool Blanket Jacket{8-20} | бирка Pendleton Woolen Mills
L.L.Bean | ллбин, лл бин | 3-12 | heritage | Bean Boots![бин бутс]{6-15}; Norwegian Sweater{4-10} | бирка L.L.Bean, Made in Maine
Woolrich | вулрич | 6-30 | heritage | Arctic Parka![арктик парка]{12-35}; Buffalo Check{4-10} | бирка Woolrich
Grenfell | гренфелл | 10-40 | heritage | Harrington{12-35}; Shooting Jacket{15-40} | ткань Grenfell Cloth
Baracuta | баракута | 6-25 | heritage | G9 Harrington![g9/г9]{10-25} | подкладка в клетку Fraser, бирка Baracuta
Private White V.C. | прайвет вайт | 15-60 | heritage | Ventile Jacket{20-60} | бирка Private White V.C. Manchester
Mackintosh | макинтош | 15-60 | heritage | Dunkeld{25-60}; Raincoat{20-60} | проклеенный прорезиненный хлопок, бирка Mackintosh Scotland
Gloverall | гловеролл | 6-20 | heritage | Monty Duffle{8-20} | деревянные пуговицы-клыки, бирка Gloverall England
Aquascutum | аквоскутум, акваскутум | 6-30 | heritage | Club Check Trench{12-35}; Vintage Mac{10-30} | клетка Club Check, бирка Aquascutum London
Daks | дакс | 4-20 | heritage | House Check{6-20} | клетка Daks
Sunspel | санспел | 3-10 | heritage | Riviera Polo{4-10} | бирка Sunspel England
John Smedley | джон смедли | 4-12 | heritage | Merino Polo{5-12}; Sea Island Cotton{5-12} | бирка John Smedley England
Hackett | хакетт, хакет | 3-12 | heritage | Aston Martin Racing{4-12} | бирка Hackett London
Pringle of Scotland | прингл | 4-15 | heritage | Argyle Cashmere{6-15} | ромбы-аргайл, бирка Pringle
Fred Perry | фред перри | 2-8 | heritage | M12 Polo![м12]{3-7}; Harrington{4-10}; Twin Tipped{3-7} | вышитый лавровый венок, бирка Made in England (M12)
Lacoste | лакост, лакосте | 2-8 | heritage | L.12.12![л1212]{3-7}; Vintage Chemise{4-12} | зелёный крокодил вышит, зубцы и чешуя видны, бирка с размером цифрой (2–8)
Ralph Lauren | ральф лорен, поло ральф лорен | 2-15 | heritage | Polo Bear![поло беар/мишка ральф]{6-20}; Big Pony{2-6}; RRL{10-40}; Purple Label{10-40}; Polo Sport{5-20}; Hi Tech{8-30} | всадник вышит ровно, бирка Polo by Ralph Lauren
RRL | ррл, дабл ар эл | 10-40 | heritage | Selvedge Jeans{12-35}; Indigo Shirt{10-25} | бирка RRL Ralph Lauren, селвидж
Tommy Hilfiger | томми хилфигер, томми | 2-10 | heritage | Vintage Flag{4-12}; Tommy Jeans 90s{4-12} | флажок-лого, бирка Tommy Hilfiger
Nautica | наутика | 2-8 | heritage | Competition{3-8}; Vintage Sailing{4-12} | бирка Nautica
Paul & Shark | пол энд шарк, пол шарк | 5-25 | heritage | Yachting Sweater{8-25} | акула на бирке, голограмма
Napapijri | напапири, напапайри | 3-12 | outdoor | Skidoo[скиду]{5-12}; Rainforest{5-12} | флаг Норвегии, бирка Napapijri
K-Way | кэй вэй, k way | 3-10 | outdoor | Le Vrai 3.0{4-10} | бирка K-Way France
Helly Hansen | хелли хансен | 3-15 | outdoor | Ocean Jacket{5-12}; Arctic Patrol{8-20}; Vintage 90s{5-15} | бирка Helly Hansen
Columbia | коламбия, колумбия куртка | 2-10 | outdoor | Bugaboo{4-10}; Titanium{4-12}; PFG{3-8} | бирка Columbia Sportswear
Jack Wolfskin | джек вольфскин | 2-8 | outdoor | Texapore{3-8} | лапа волка
Marmot | мармот | 3-12 | outdoor | Precip{4-10}; 8000M Parka{10-30} | бирка Marmot
Mountain Hardwear | маунтин хардвеар | 3-12 | outdoor | Ghost Whisperer{8-18} | бирка Mountain Hardwear
Outdoor Research | аутдор рисерч | 4-15 | outdoor | Ferrosi{4-10}; Foray{8-18} | бирка Outdoor Research
Acronym | акроним | 40-200 | outdoor | J1A-GT{80-200}; P10-DS{40-90}; 3A-1 Bag{30-80} | бирка ACRONYM с номером модели, гравировка на молниях
Maharishi | махариши | 6-25 | outdoor | Snopants{8-25}; Dragon Camo{8-25} | бирка Maharishi, вышитый дракон
# ─────────────── спорт / кроссовки ───────────────
Nike | найк, найки, найка | 3-20 | sport | Air Force 1![эйр форс/аир форс/форсы]{4-9}; Air Max 90![аир макс 90/эйр макс 90]{4-10}; Air Max 95![аир макс 95]{5-14}; Air Max 97![аир макс 97]{5-14}; Air Max 1{5-14}; Air Max Plus![air max tn/аир макс тн/тнки найк]{5-14}; Dunk Low![данк лоу/данки]{5-15}; Dunk High{6-15}; SB Dunk![сб данк]{8-40}; Air Jordan 1![джордан 1/джорданы]{8-30}; Blazer Mid{3-8}; Cortez![кортез]{3-8}; Vomero 5![вомеро]{6-14}; Shox{5-12}; P-6000{4-9}; Air Huarache![хуарачи]{4-9}; ACG{5-25}; Tech Fleece![теч флис/тех флис]{4-10}; Windrunner{3-8}; Vapormax![вапормакс]{5-12}; Pegasus{3-8}; Zoom Spiridon{6-14}; Air Rift{4-10}; Total 90{4-12}; Mercurial{4-12} | ровная прошивка свуша, бирка с артикулом формата XX0000-000 (совпадает с коробкой), запах клея — признак подделки
Nike ACG | найк асг, найк ацг | 5-25 | sport | Mountain Fly{10-25}; Lahar{8-18}; Smith Summit{6-15}; Polartec Wolf Tree{5-12} | вышивка ACG с треугольником
Jordan | джордан, джорданы, аир джордан | 6-40 | sport | Air Jordan 1 High OG![джордан 1 хай]{10-35}; Air Jordan 4![джордан 4]{12-35}; Air Jordan 3{10-30}; Air Jordan 11{12-30}; Air Jordan 6{10-25}; Travis Scott Jordan{40-150} | номер на бирке язычка = артикул коробки, Wings-лого ровное
Adidas | адидас, адидасы | 2-15 | sport | Samba[самба адидас/самбы]{5-12}; Gazelle[газели адидас]{4-10}; Campus 00s[кампус адидас]{4-10}; Spezial![спешл]{5-12}; Superstar{3-7}; Stan Smith![стэн смит]{3-8}; Forum{3-8}; Handball Spezial{5-12}; Firebird{4-10}; ZX 8000{5-12}; Ozweego{4-9}; Adizero{4-10}; Predator{4-12}; Copa Mundial{5-12}; Wales Bonner Samba{15-40} | три полоски равной ширины, бирка с артикулом формата AB1234 (совпадает с коробкой)
Yeezy | изики, изи, йизи, йези | 6-40 | sport | Yeezy Boost 350![изи 350/изики 350]{8-20}; Yeezy 700![изи 700]{10-25}; Foam Runner![фоам раннер]{6-15}; Yeezy Slide![изи слайд]{5-12}; Yeezy 500{8-20}; Gap Hoodie{10-30} | у 350 V2 — прозрачная полоса со стежками, бирка с QR-кодом adidas, буст в подошве виден
New Balance | нью беланс, нью баланс, нб | 3-20 | sport | 990v3![990]{8-20}; 991 Made in UK![991]{10-25}; 992{10-25}; 993{8-20}; 2002R![2002р]{6-14}; 550![550 нб]{5-12}; 530{4-9}; 574{3-7}; 1906R{6-14}; 9060![9060]{8-18}; 327{3-8}; 1500 Made in England{10-25} | Made in USA/UK — ярлык на язычке, буква N ровная, номер артикула на язычке совпадает с коробкой
Asics | асикс, асикс | 3-15 | sport | Gel-Kayano 14![каяно 14/кайано]{6-14}; Gel-1130![1130]{5-12}; Gel-NYC{6-14}; GT-2160{6-14}; Gel-Lyte III{5-12}; Gel-Nimbus{4-10}; Gel-Quantum{4-10}; Novablast{4-10} | полосы Asics на боку, бирка с артикулом 1201A000
Onitsuka Tiger | онитсука тайгер, онитсука | 4-12 | sport | Mexico 66![мексико 66]{5-12}; Serrano{4-10} | полосы Tiger, бирка Onitsuka Tiger
Mizuno | мизуно | 3-12 | sport | Wave Rider 10{6-14}; Wave Prophecy{6-14}; Morelia{6-14} | лого «бегущая птица»
Saucony | сокони, саукони | 3-12 | sport | Shadow 6000{5-12}; Grid Azura{5-12}; Jazz{3-7} | бирка Saucony
Hoka | хока, хока онеон | 4-14 | sport | Clifton[клифтон]{5-12}; Bondi[бонди]{6-14}; Speedgoat![спидгоат]{6-14}; Mafate{6-14} | бирка Hoka
On Running | он раннинг, он клауд | 4-14 | sport | Cloudmonster![клауд монстр]{6-14}; Cloud 5{5-12}; Cloudtilt{8-16}; Loewe On{20-45} | «облачка»-элементы подошвы, бирка On Swiss Engineering
Puma | пума | 2-10 | sport | Suede Classic{3-7}; Speedcat{4-10}; Palermo{4-10}; Mostro{5-12}; Fenty Creeper{5-12} | формстрип ровный
Reebok | рибок, рибок | 2-12 | sport | Instapump Fury![инстапамп/инста памп/памп фьюри]{8-20}; Club C{3-7}; Classic Leather{3-7}; Question Mid{8-18}; Beatnik{6-14}; Kamikaze{6-14} | бирка Reebok с артикулом, насос Pump работает
Vans | ванс | 2-8 | sport | Old Skool![олд скул]{3-7}; Sk8-Hi{3-7}; Authentic{2-5}; Era{2-5}; Knu Skool{3-8}; Vault{4-12} | «волна» Jazz Stripe, вафельная подошва, бирка с артикулом VN000
Converse | конверс, конверсы | 2-8 | sport | Chuck 70![чак 70]{4-9}; Chuck Taylor{2-5}; One Star{3-8}; Run Star Hike{4-9} | у Chuck 70 — кремовая подошва и толстая нашивка на пятке
Fila | фила | 2-6 | sport | Disruptor{3-6}; Vintage Track{4-12} | бирка Fila
Kappa | каппа | 2-6 | sport | Banda Track{3-8}; Omini Logo{3-6} | лого Omini (спина к спине)
Sergio Tacchini | серджио таккини | 3-12 | sport | Ghibli Track{5-15}; Dallas{5-15}; Vintage 80s{6-20} | бирка Sergio Tacchini, лого ST
Ellesse | эллесс, эллессе | 2-8 | sport | Vintage Ski{4-12}; Piccolo Track{3-8} | лого-«половинка мяча»
Diadora | диадора | 2-8 | sport | Heritage{4-10}; N9000{3-8}; Borg Elite{4-10} | бирка Diadora Heritage
Umbro | умбро | 2-8 | sport | Vintage Kit{4-15}; Diamond Track{3-8} | ромбы Umbro
Le Coq Sportif | ле кок спортиф | 2-8 | sport | Arthur Ashe{3-8} | петушок
Lotto | лотто | 2-6 | sport | Tokyo{3-7}; Vintage Track{3-8} | бирка Lotto
Hummel | хаммел, хуммель | 2-6 | sport | Retro Kit{3-8} | шевроны Hummel
Champion | чемпион кофта, чемпион худи | 2-8 | sport | Reverse Weave![реверс вив]{4-12}; Vintage USA{6-20} | вышитая C на рукаве, у Reverse Weave — бирка с годом
~Starter | стартер куртка | 3-12 | sport | Satin Jacket{6-15}; Half Zip Pullover{6-15} | бирка Starter Black Label
Mitchell & Ness | митчелл энд несс | 3-10 | sport | Swingman Jersey{4-10} | бирка Mitchell & Ness Authentic
Russell Athletic | рассел | 2-6 | sport | Vintage Crewneck{3-8} | бирка Russell Athletic
Karhu | карху | 3-10 | sport | Fusion 2.0{4-10}; Aria{4-10} | медведь на боку
Autry | отри | 5-15 | sport | Medalist{6-15} | флаг на заднике, Made in Vietnam
Veja | вежа, вежа кроссовки | 3-10 | sport | V-10{4-10}; Campo{4-10} | V на боку, бирка Veja
Axel Arigato | аксель аригато | 5-15 | sport | Clean 90{6-14} | бирка Axel Arigato
Camper | кампер | 3-10 | shoes | Pelotas{4-10}; Runner K21{4-10}; Camperlab{8-25} | клеймо Camper Mallorca
Dr. Martens | доктор мартинс, мартинсы | 3-14 | shoes | 1460![1460/мартинсы 1460]{5-12}; 1461{4-10}; Jadon{6-14}; 2976 Chelsea{5-12}; Made in England{10-25}; 101{4-10} | желтая строчка по рантe, бирка AirWair на пятке, Made in England — линия Vintage
Timberland | тимберленд, тимберленды, тимбы | 3-15 | shoes | 6-Inch Premium![6 inch/желтые тимберленды]{6-14}; 3-Eye Lug{6-14}; Euro Hiker{5-12}; Field Boot{5-12} | дерево на боку чёткое, коробка с артикулом 10061
Red Wing | ред винг | 12-35 | shoes | Iron Ranger![айрон рейнджер]{15-35}; Moc Toe 875![мок тоу]{15-35}; Beckman{15-35}; Blacksmith{15-35} | клеймо Red Wing на язычке, Made in USA, номер модели внутри
Danner | даннер | 8-25 | shoes | Mountain Light{12-30}; Danner Light{12-30} | бирка Danner Portland, Vibram
Clarks | кларкс | 3-12 | shoes | Wallabee![валлаби/уоллаби]{6-14}; Desert Boot[дезерт бут]{4-10}; Desert Trek{6-14} | клеймо Clarks Originals, каучуковая подошва
Paraboot | парабут | 10-30 | shoes | Michael[мишель парабут]{12-30}; Chambord{12-30}; Avignon{12-30} | клеймо Paraboot, зелёная бирка
Church's | черчс, чёрчс | 10-35 | shoes | Shannon[шэннон черчс]{15-35}; Consul{12-30}; Burwood{12-30} | клеймо Church's England
Grenson | гренсон | 6-20 | shoes | Fred{8-20}; Nanette{8-20} | клеймо Grenson Northampton
Loake | лоук | 4-12 | shoes | 1880 Range{6-15} | клеймо Loake Shoemakers
Tricker's | трикерс | 12-35 | shoes | Stow{15-35}; Bourton{15-35} | клеймо Tricker's England
Crockett & Jones | крокетт энд джонс | 12-35 | shoes | Coniston{15-35}; Chelsea 8{15-35} | клеймо Crockett & Jones Northampton
Alden | олден | 15-45 | shoes | Indy 405![инди]{20-45}; Cordovan 990{20-50} | клеймо Alden, кордован Horween
Allen Edmonds | аллен эдмондс | 6-20 | shoes | Park Avenue{8-20}; Strand{8-20} | клеймо Allen Edmonds USA
Solovair | соловейр | 6-18 | shoes | 8 Eye Derby{8-18} | клеймо Solovair Made in England
Blundstone | бландстоун, бланстоун | 4-12 | shoes | 500 Chelsea[бландстоун 500]{5-12}; 1306{5-12} | клеймо Blundstone Tasmania
UGG | угги, уги, агг | 3-12 | shoes | Classic Mini![угги мини]{4-9}; Tasman[тасман]{5-12}; Ultra Mini{5-12}; Lowmel{5-12} | бирка с голограммой/QR, натуральная овчина, на подошве — UGG и солнце
Birkenstock | биркеншток, биркенштоки | 2-12 | shoes | Boston[бостон биркеншток]{6-14}; Arizona{3-8}; Tokio{6-14}; London{5-12} | клеймо Birkenstock на стельке, пробковая подошва
Sorel | сорел | 3-10 | shoes | Caribou{4-10}; Joan of Arctic{4-10} | бирка Sorel
Moon Boot | мун бут, мунбуты | 3-10 | shoes | Icon{4-10} | надпись MOON BOOT на голенище
Ecco | экко | 2-8 | shoes | Biom{3-8} | клеймо ECCO
Premiata | премиата | 6-18 | shoes | Mick{8-18}; Lander{8-18} | клеймо Premiata Made in Italy
Diemme | дьемме | 6-18 | shoes | Roccia Vet{8-18} | клеймо Diemme Italy
Lowa | лова | 4-12 | shoes | Renegade{5-12}; Zephyr{5-12} | бирка Lowa Germany
Meindl | майндл | 5-14 | shoes | Island{6-14}; Borneo{6-14} | бирка Meindl
Hanwag | ханвег | 5-14 | shoes | Tatra{6-14} | бирка Hanwag Bavaria
Scarpa | скарпа | 5-14 | shoes | Mojito[мохито скарпа]{5-12}; Zodiac{6-14} | бирка Scarpa Italy
La Sportiva | ла спортива | 5-14 | shoes | TX4{6-14}; Bushido{6-14} | бирка La Sportiva
Merrell | меррелл | 2-8 | shoes | Moab{3-8}; Jungle Moc{3-7} | бирка Merrell
Keen | кин | 2-8 | shoes | Newport{3-8}; Jasper{3-8} | бирка Keen
# ─────────────── контемпорари / премиум ───────────────
Acne Studios | акне студиос, акне студиус | 6-35 | contemporary | Face Patch![фейс патч/смайлик акне]{6-15}; Musubi Bag{15-40}; Jensen Boots{12-30}; 1996 Jeans{6-15}; Velocite{12-30}; Oversized Scarf{5-12} | бирка Acne Studios Stockholm с кодом, лицо-смайлик вышито ровно
Our Legacy | ауэр легаси, авер легаси | 6-30 | contemporary | Box Shirt{8-20}; Third Cut Jeans{8-20}; Camion Boots{12-30} | бирка Our Legacy
A.P.C. | апс, а п с, апс джинс | 3-15 | contemporary | Petit New Standard![петит нью стандарт]{5-12}; Half-Moon Bag{10-25} | бирка A.P.C. Paris, сухой селвидж
AMI Paris | ами париж, ами | 4-15 | contemporary | Ami de Coeur![ами де кёр]{5-12} | сердечко с A, бирка Ami Paris
Lemaire | лемер, лемэр | 10-40 | contemporary | Croissant Bag![сумка круассан]{20-50}; Twisted Shirt{10-25} | бирка Lemaire Paris
Jacquemus | жакмюс, жакмус | 8-35 | contemporary | Le Chiquito![шикито]{20-45}; Le Bambino{25-60}; Le Grand Bambino{25-60} | бирка Jacquemus, металлическая надпись на сумке
Isabel Marant | изабель марант | 6-30 | contemporary | Bekett![бекетт]{8-20}; Dicker Boots{12-30} | бирка Isabel Marant Étoile
Maison Kitsune | мейсон китсуне, китсуне | 3-12 | contemporary | Fox Head Patch![лиса китсуне]{4-10} | вышитая голова лисы
Wales Bonner | уэльс боннер | 8-30 | contemporary | Adidas Samba Wales Bonner{15-40}; Track Jacket{12-30} | бирка Wales Bonner
Ganni | ганни | 3-15 | contemporary | Logo Hoodie{4-10}; Western Boots{8-20} | бирка Ganni
Toteme | тотем сумка, toteme scarf | 8-30 | contemporary | Scarf Jacket{12-30}; T-Lock Bag{15-40} | бирка Totême
~The Row | зе роу | 25-150 | contemporary | Margaux{80-200}; Ginza Sandals{30-70} | бирка The Row, минимализм
Khaite | кайт | 15-60 | contemporary | Danielle Jeans{15-40}; Marion Boots{25-60} | бирка Khaite
Nanushka | нанушка | 6-25 | contemporary | Vegan Leather{8-25} | бирка Nanushka
Self-Portrait | селф портрет | 6-25 | contemporary | Lace Dress{8-25} | бирка self-portrait
Zimmermann | циммерманн, зиммерман | 10-40 | contemporary | Floral Dress{12-40} | бирка Zimmermann Australia
Zadig & Voltaire | задиг вольтер, задиг и вольтер | 4-15 | contemporary | Rock Clutch{6-15}; Wings Tee{3-8} | крылья, бирка Zadig & Voltaire
The Kooples | зе куплс | 3-12 | contemporary | Leather Jacket{8-20} | бирка The Kooples
Sandro | сандро | 3-12 | contemporary | Leather Jacket{8-25}; Tweed Jacket{6-15} | бирка Sandro Paris
Maje | маже, мажe | 3-12 | contemporary | M Bag{8-20}; Tweed Dress{5-12} | бирка Maje
Ba&sh | баш, ба энд ш | 3-12 | contemporary | Silk Dress{5-12} | бирка ba&sh
Iro Paris | иро париж | 4-15 | contemporary | Leather Biker{10-25} | бирка IRO Paris
Paul Smith | пол смит | 3-15 | contemporary | Artist Stripe{4-12}; Suit{10-30} | полосатая подкладка Artist Stripe
Ted Baker | тед бейкер | 2-8 | contemporary | Suit{4-12} | бирка Ted Baker London
AllSaints | олсейнтс, олл сейнтс | 3-12 | contemporary | Cargo Biker{8-20}; Leather Jacket{8-20} | бирка AllSaints Spitalfields
Rag & Bone | рэг энд боун | 3-12 | contemporary | Fit 2 Jeans{4-10} | бирка rag & bone NY
Filippa K | филиппа к | 3-10 | contemporary | Wool Coat{6-15} | бирка Filippa K
Tiger of Sweden | тайгер оф свиден | 3-10 | contemporary | Suit{5-12} | бирка Tiger of Sweden
J.Lindeberg | джей линдеберг | 3-10 | contemporary | Golf Jacket{4-10} | бирка J.Lindeberg
Norse Projects | норс проджектс | 4-15 | contemporary | Ystad{6-15} | бирка Norse Projects
Han Kjobenhavn | хан копенгаген | 4-15 | contemporary | Boxy Shirt{5-12} | бирка Han Kjøbenhavn
Holzweiler | хольцвайлер | 4-15 | contemporary | Scarf{3-8}; Down Jacket{10-25} | бирка Holzweiler
Stutterheim | стуттерхайм | 4-12 | contemporary | Stockholm Raincoat{5-12} | прорезиненный плащ, бирка Stutterheim
~Rains | rains дождевик, рейнс дождевик | 2-7 | contemporary | Long Jacket{3-7} | бирка RAINS Denmark
Samsoe Samsoe | самсе самсе | 2-8 | contemporary | Wool Coat{4-10} | бирка Samsøe Samsøe
Soulland | соулланд | 3-10 | contemporary | Logo Tee{3-8} | бирка Soulland
Kenzo | кензо | 3-15 | contemporary | Tiger Sweatshirt![тигр кензо]{5-12}; Boke Flower{4-10} | вышитый тигр рельефный, бирка Kenzo Paris
Moschino | москино | 3-15 | contemporary | Teddy Bear{5-12}; Love Moschino{2-6}; Cheap and Chic{6-20} | бирка Moschino Couture!/Love Moschino
Hugo Boss | хуго босс, хьюго босс | 2-10 | contemporary | Boss Orange{3-8}; Suit{6-20} | бирка Hugo Boss
Armani | армани, джорджио армани | 3-20 | contemporary | Giorgio Armani Black Label{15-60}; Emporio Armani{4-12}; Armani Jeans{3-8} | бирка Giorgio Armani с номером
Calvin Klein | кельвин кляйн, келвин кляйн | 2-8 | contemporary | CK Jeans 90s{4-12}; Calvin Klein 205W39NYC{15-40} | бирка Calvin Klein
Guess | гесс, гес | 2-6 | contemporary | Vintage Jeans{3-8} | бирка Guess Jeans USA
Philipp Plein | филипп плейн | 5-25 | contemporary | Skull Sneakers{8-20}; Biker Jacket{15-40} | бирка Philipp Plein, стразы-черепа
Dsquared2 | дискваред, дсквеид, дискваред2 | 4-20 | contemporary | Cool Guy Jeans{6-15}; Icon Hoodie{5-12} | бирка Dsquared2 Made in Italy, кожаная нашивка на джинсах
Michael Kors | майкл корс | 3-12 | bags | Jet Set{5-12}; Selma{5-12} | металлическая табличка MK, серийник
Coach | коуч сумка, коач сумка | 3-15 | bags | Tabby{10-25}; Willis{6-15}; Vintage Leather{6-20} | креативный патч с серийным номером внутри
Longchamp | лонгшамп, лонгчамп | 3-10 | bags | Le Pliage![ле плияж]{3-8} | кожаный клапан с наездником, Made in France
Furla | фурла | 3-12 | bags | Metropolis{5-12}; 1927{5-12} | бирка Furla с серийником
Goyard | гойяр, гоярд | 40-200 | bags | St. Louis Tote[сен луи]{60-150}; Saint Sulpice{30-70}; Anjou{80-180} | ручная роспись «шевроны», надписи на ручках
# ─────────────── российские марки ───────────────
Питерский Щит | питерский щит, spb shield | 3-12 | russia | Bomber{6-15}; Hoodie{4-10}; Zenit Collab{6-15} | бирка с щитом
Gosha Rubchinskiy | гоша рубчинский, рубчинский | 6-40 | russia | Paccbet Collab{8-25}; Fila Gosha{10-30}; Kappa Gosha{8-25}; Burberry Gosha{20-60}; Adidas Gosha{10-30}; Logo Hoodie{10-30} | бирка Gosha Rubchinskiy с кириллицей, у коллабов — двойная бирка
PACCBET | рассвет пакбет, paccbet | 4-20 | russia | Logo Hoodie{6-15}; Vans Paccbet{8-20} | бирка PACCBET с кириллицей
Alexander Terekhov | александр терехов, терехов | 8-40 | russia | Coat{15-40}; Dress{10-30} | бирка Alexander Terekhov
Ulyana Sergeenko | ульяна сергеенко | 15-80 | russia | Demi-Couture{30-100} | бирка Ulyana Sergeenko
Vika Gazinskaya | вика газинская | 8-35 | russia | Dress{10-30} | бирка Vika Gazinskaya
Yasya Minochkina | яся миночкина | 5-25 | russia | Knit{6-20} | бирка Yasya Minochkina
Finn Flare | финн флаер, фин флер | 2-8 | russia | Down Jacket{3-10} | бирка Finn Flare
Henderson | хендерсон костюм | 2-8 | russia | Suit{3-10} | бирка Henderson
Lichi | lichi платье | 2-6 | russia | Dress{2-6} | бирка Lichi
Kanzler | канцлер костюм | 2-6 | russia | Suit{3-8} | бирка Kanzler
Thomas Munz | томас мюнц | 2-8 | russia | Boots{3-8} | бирка Thomas Münz
# ─────────────── очки ───────────────
Ray-Ban | рэй бан, рей бан, рэйбан | 2-10 | eyewear | Wayfarer[вайфарер]{3-8}; Aviator{3-8}; Clubmaster[клабмастер]{3-8}; Round Metal{3-8}; Vintage B&L{8-25} | гравировка RB на левом стекле, номер модели на дужке, у винтажа — B&L
Oakley | окли, оукли | 3-20 | eyewear | Juliet[джульет]{15-45}; Mars{12-35}; Penny{12-35}; Romeo{12-35}; Eye Jacket{6-15}; Frogskins{3-8}; Radar{5-12}; Medusa{10-30} | X-Metal без следов краски, гравировка O на стеклах, номер на дужке
Persol | персоль | 4-15 | eyewear | 714 Steve McQueen![714]{8-20}; 649{5-12} | стрела Supreme Arrow на дужке
Gentle Monster | джентл монстр | 4-15 | eyewear | Lang{5-12}; Her{5-12} | бирка Gentle Monster, номер модели
Mykita | микита | 6-20 | eyewear | Lessrain{8-20} | безвинтовые шарниры
Moscot | москот | 6-18 | eyewear | Lemtosh![лемтош]{8-18} | бирка Moscot NYC
Oliver Peoples | оливер пиплс | 8-25 | eyewear | Gregory Peck{10-25} | бирка Oliver Peoples
Lindberg | линдберг | 10-40 | eyewear | Air Titanium{12-35} | безвинтовой титан, гравировка Lindberg
Jacques Marie Mage | жак мари маж | 25-80 | eyewear | Dealan{30-70} | номерная гравировка тиража
Matsuda | мацуда | 15-60 | eyewear | M2809{20-60} | гравировка Matsuda Japan
Cazal | казал | 8-40 | eyewear | 607{12-35}; 163{12-35} | гравировка Cazal на дужке, Made in Germany
Dita | дита | 15-50 | eyewear | Mach One{20-60}; Flight{15-40} | гравировка DITA
Kuboraum | кубораум | 12-35 | eyewear | Mask{15-35} | бирка Kuboraum Berlin
Ic! Berlin | айси берлин | 6-20 | eyewear | Spring{8-20} | безвинтовые шарниры
Garrett Leight | гаррет лейт | 6-20 | eyewear | Hampton{8-20} | бирка Garrett Leight
Carrera | каррера | 3-12 | eyewear | Champion{4-10}; Vintage 80s{6-20} | гравировка Carrera на дужке
Cartier | картье | 25-300 | eyewear | Santos Glasses{40-120}; C Decor{30-90}; Love Bracelet{150-450}; Juste un Clou{150-400} | гравировка Cartier и серийник, на очках — пантера/C на дужке
Porsche Design | порше дизайн | 6-30 | eyewear | P8478{10-30} | бирка Porsche Design
"""
