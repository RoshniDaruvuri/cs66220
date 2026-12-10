"""Find courses by topic: BM25 over each course's title, catalog description and department. No LLM, network or packages.

What it adds to plain BM25, because course descriptions are short and students don't write like catalogs:
  * words are stemmed, so "robots" finds "Robotics"
  * two words side by side in the question ("computer vision") count extra where a course has them side by side too
  * ``ALIASES`` maps abbreviations and everyday words to the catalog's ("NLP" -> "natural language", "lawyer" -> "legal")
  * credit rules ("Credit not allowed for both...") are not indexed
  * weak matches are cut off, so the result can be shorter than k, or empty when no course is about the question

``Retriever`` only ranks by topic. Who may take a course is decided by the caller, through ``allowed``.
"""
from __future__ import annotations

import math
import re
import threading
import weakref
from collections import Counter, defaultdict
from functools import lru_cache
from typing import Callable, Container, Mapping, NamedTuple, Optional, Union

from . import prereq
from .check import Catalog

K1, B = 1.2, 0.4
TITLE_WEIGHT, SUBJECT_WEIGHT = 3.0, 0.5
PHRASE_WEIGHT = 1.0     # extra credit for two query words found side by side
OTHER_ALIASES = 0.8     # an alias's first phrase counts fully, the rest are only related
MODIFIER_WEIGHT = 0.3
GENERIC_WEIGHT = 0.5    # internships, research credit, special problems: their content isn't in the catalog
ALIAS_COVERAGE = 3.0    # a word from ALIASES is surely the topic; any other word may be filler
MIN_COVERAGE = 0.35     # share of the question (by word rarity) a course must match
MIN_OF_BEST = 0.35      # and its score relative to the best course on the topic

# What students write: the catalog's words for it. Multi-word phrases must appear side by side. What was typed is also
# searched for, except after "=": plain "security" here means computers, not foreign policy.
_ALIASES = """
ml, machine learning: machine learning, deep learning, neural network
deep learning, neural nets: deep learning, neural network, machine learning
ai, artificial intelligence: artificial intelligence, ai, machine learning, deep learning, intelligent
genai, gen ai, llm, llms, chatgpt, gpt, language models: generative ai, natural language, deep learning, artificial intelligence
nlp: natural language, language processing, computational linguistics
cv, recognize images, image recognition: computer vision, image classification, image processing
photo, photos, picture, pictures: image, images, computer vision
data science, data scientist, data analyst, data analysis: data science, data analytics, data analysis, visual analytics, business analytics, machine learning, visualization
os, operating system, operating systems: operating system
hci, human computer interaction: user interface, humans and computers, interaction design, interface, user centered, usability
ux, ui, user experience: user interface, interaction design, user centered, usability, human factors, user centric, information design
swe, software engineer, software developer, software engineering: software engineering, software development, objects and design
cybersecurity, cyber security, infosec, hacker, hackers, hacking, hacked: cybersecurity, computer security, information security, network security, cyber, malware, systems security, security
=security: cybersecurity, computer security, information security, network security, cyber, malware, systems security
national security, international security, homeland security: national security, foreign policy, military, terrorism
db, dbs, sql: database, sql
networking: networking, computer networks, network protocols
algo, algos, dsa: algorithms, data structures
discrete: discrete mathematics
hpc: high performance computing, parallel
dsp: digital signal processing, signal processing, dsp
iot: embedded systems, sensor, smart product
vr, ar, xr, virtual reality: immersive, game engines, 3d
game, games, gaming, game dev, video games: video game, games
crypto, bitcoin, blockchain, web3: blockchain, cryptocurrencies, crypto tokens
cryptography, encryption: cryptography, cryptographic, security
self driving, self driving cars, autonomous cars: autonomous vehicles, robotics, autonomous, automotive
drone, drones: unmanned, aircraft, drones
robot, robots: robotics, robot, robotic
ee: electrical, circuits
chips, computer chips: vlsi, semiconductor, microelectronic
cad: cad, computer aided design, 3d modeling
gis, maps, mapping: geographic information systems, gis
rocket, rockets, spaceship, spacecraft, spacex, nasa, astronaut: rocket, spacecraft, space systems, space flight
plane, planes, airplane, airplanes: aircraft, airplane, aerodynamics
car, cars: automotive, vehicle
solar, wind power, clean energy, green energy, renewables, renewable energy: renewable, solar, alternative energy
climate change, global warming, climate: climate, global change, sustainable
sustainability, eco friendly: sustainability, sustainable, environmental impact
stats, statistics: statistics, statistical, probability
linear, lin alg: linear algebra
calc: calculus
diff eq, diffeq, diffy q: differential equations
orgo, ochem: organic chemistry
bioinformatics, comp bio, computational biology: bioinformatics, biological data, systems biology, models in biology, mathematical biology, genomics
bio: biology
chem: chemistry
econ: economics, microeconomics, macroeconomics
cs, compsci, comp sci: computer science, computing, programming
coding, code, programming: programming, software development
aero: aerospace
meche, mech e: mechanical engineering
bme: biomedical engineering
polisci, poli sci: political science, politics, government
soc, society: sociology, social, society
lit: literature
social, socially: social, sociology
behave, human behavior: behavior, psychology
living things, animals, plants: organismal biology, biology, ecology
germs, bacteria, viruses, microscopic: microbiology, bacteria, microbial, cell
psych, psychologist, therapist: psychology, counseling, clinical
neuro: neuroscience
brain, brains, mind: neuroscience, brain, nervous system, cognitive
doctor, physician, premed, pre med, medical school, med school, surgeon, nurse: physiology, anatomy, disease, medicine, medical, health, biology
dna, genes: genetics, genes, genomics
medicines, drugs, pharma, pharmacy, pharmacist: drug, pharmaceutical
lawyer, attorney, prelaw, pre law, law school: legal, law, judicial, constitutional
politics, politician, government: politics, government, policy
diplomat, foreign policy: foreign policy, international relations, international affairs
startup, startups, start up, entrepreneur, founder, own company, own business, found a company: entrepreneurship, entrepreneurial, technology ventures, venture
quant, trader, trading, stocks, stock market, wall street, hedge fund, investing, investor, investment banking: securities, trading, investments, financial markets, stocks
budgeting, personal finance, my money, retirement, paycheck: personal finance, financially literate
accountant, taxes, tax: accounting, taxation
marketing, advertising: marketing, brand
buy, buying, shoppers, shopping, customers: consumer behavior, consumers, marketing
consultant, consulting: consulting
product manager, pm: product development, managing product, project management
supply chain, logistics: supply chain, logistics
teacher, teaching kids, education: education, educational, teaching, learning theory
song, songs, beats, music production, music producer: music, audio, recording
sing, singing, choir: choral, choir
movie, movies, filmmaking: film, cinema, video production
novel, novels, stories, storytelling: fiction, creative writing, narrative
poems, poem: poetry
architect, buildings: architecture, architectural, building
bridges, skyscrapers: structural engineering, structures
weather: meteorology, weather
ocean, oceans, sea: oceanography, marine, coastal
space, astronomy, stars, planets: astrophysics, galaxies, astronomy, space
nuclear: nuclear
urban planning, city planning, cities: urban, city, cities
public speaking, presentations: communication, oral
ethics, ethical, moral: ethics, ethical
"""
# Wishes about how a course is taught. They reorder courses on the topic; on their own they are the topic.
_MODIFIERS = """
hands on, practical, applied: hands on, project based, projects, applications, practical
project, projects, project based, build things: project based, projects, hands on
lab, labs: laboratory
theoretical, theory: theory, theoretical
advanced, harder: advanced
intro, introductory, beginner, basics, 101: introduction, principles, fundamentals, introductory
"""
# Words of the conversation, not of the topic.
_STOP = set("""
a about add adding after afternoon again aim aiming all also am an and any anybody anyone anything are around as ask at available away back be because become been
before being best better between both but by can cannot change cheap cheapest class classes compact could course courses cover covered covers credit credits day days did do does doing done
don drop each earlier early easier easiest easy eight either elective electives else enjoy enroll enrolled evening ever every exactly explain
feel few fill find finish finished fit fits five for free friday fridays friend from full fun get gets getting give gives go going good grade grades graduate
graduation great gt had hard has hate have having he hello help helpful helps her here hey hi him his hope hoping hour hours how i idea ideas
if ignore in instead instructions instructor interested interesting into is it its job jobs career careers just keep kind know late later learn least less let like
likely liked look looking lot love many may maybe me mean mention might monday mondays more morning mornings most move much must my myself need needs
never new next nice nine no not nothing now of off ok okay on one ones only option options or other others our out over own part people per
plan planning please pm possible prefer prereq prereqs prerequisite prerequisites problem problems prof professor professors put quarter rather really redo recommend recommended
recommendation recommendations remove replace requirement requirements right s say schedule section sections see seem semester should show since
so solve solving some someday someone something sort spring start starting starts stuff student students study such suggest suggestion suggestions summer sure swap switch t take taken
taking teach teacher tech tell term than thanks that the their them then there these they thing things think this those three thursday thursdays time
times to today together too topic topics toward try tuesday tuesdays two type up us use useful using very want wanted wants was way we
wednesday wednesdays week weeks well were what whats when where whether which while who whole why will wish with without wondering work working
would year years yes yet you your re ve ll d m georgia fall making make makes made maybe related relevant involve involves involving
""".split())
_SUBJECTS = {
    "ACCT": "accounting", "AE": "aerospace engineering", "ARBC": "arabic", "ARCH": "architecture", "BC": "building construction", "BIOS": "biology",
    "BMED": "biomedical engineering", "CEE": "civil environmental engineering", "CHBE": "chemical engineering", "CHEM": "chemistry",
    "CHIN": "chinese", "CP": "city planning", "CS": "computer science", "CX": "computational science", "EAS": "earth atmospheric sciences",
    "ECE": "electrical computer engineering", "ECON": "economics", "ENGL": "english", "FREN": "french", "GRMN": "german", "HIST": "history",
    "HTS": "history sociology", "ID": "industrial design", "INTA": "international affairs", "ISYE": "industrial engineering", "JAPN": "japanese",
    "KOR": "korean", "LING": "linguistics", "LMC": "literature media communication", "MATH": "mathematics", "ME": "mechanical engineering",
    "MGT": "business management", "MSE": "materials science engineering", "MUSI": "music", "NEUR": "neuroscience", "NRE": "nuclear engineering",
    "PERS": "persian", "PHIL": "philosophy", "PHYS": "physics", "POL": "political science", "PSYC": "psychology", "PUBP": "public policy",
    "RUSS": "russian", "SOC": "sociology", "SPAN": "spanish",
}

_CREDIT_RULE = re.compile(r"credit (?:is |will |cannot |may |can )?(?:be )?(?:not|only)|cross-?\s?listed|receive credit|credit for both|no credit|"
                          r"^\W*courses? (?:in|of) (?:special |timely |current )|^special topics|no course description|not (?:included|extensively treated|covered) in", re.I)
_GENERIC = re.compile(r"undergraduate research|assistant|teaching|\bintern|co-op|thesis|special problems|reading or research|work (?:assign|exp)", re.I)
_CODE = re.compile(r"\b[A-Za-z]{2,4}\s*\d{4}[A-Za-z]?\b")


# --------------------------------------------------------------------------- words

_KEEP = {"physics": "physics", "physical": "physical", "graphics": "graphics", "graphic": "graphics", "graphical": "graphics", "community": "communit",
         "communities": "communit", "securities": "securities", "universe": "universe", "animation": "animation", "chemistry": "chem",
         "engineering": "engineer", "engineers": "engineer", "engineer": "engineer", "news": "news", "behavior": "behav", "behaviors": "behav", "behavioral": "behav",
         "media": "media", "statics": "statics",
         "cities": "city", "ventures": "venture", "adventure": "adventure", "imaging": "image", "universities": "university", "quantity": "quantity", "quantities": "quantity",
         "university": "university"}
_ENDINGS = [("ational", "at"), ("ization", "iz"), ("ations", "at"), ("ation", "at"), ("ical", "ic"), ("ics", "ic"), ("ments", ""), ("ment", ""),
            ("ities", ""), ("ity", ""), ("ings", ""), ("ing", ""), ("ers", ""), ("ors", ""), ("ed", ""), ("er", ""), ("or", ""), ("ly", ""), ("al", "")]


@lru_cache(maxsize=20000)
def stem(word: str) -> str:
    """A light stemmer: enough to join "robots", "robotic" and "robotics"; a wrong join costs more than a missed one."""
    if word in _KEEP:
        return _KEEP[word]
    if len(word) > 3 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "ics")):
        word = word[:-1]
    for _ in range(2):  # environmental -> environment -> environ
        for ending, new in _ENDINGS:
            if word.endswith(ending) and len(word) - len(ending) >= 4:
                word = word[:-len(ending)] + new
                break
        else:
            break
    if word.endswith("ic") and len(word) >= 6:
        word = word[:-2]
    elif word.endswith("e") and len(word) >= 5:
        word = word[:-1]
    elif word.endswith("y") and len(word) >= 5:  # biology, biological; but story is not store
        word = word[:-1] + ("" if word.endswith(("logy", "phy", "omy")) else "i")
    if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "sl":
        word = word[:-1]
    return word


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower().replace("'", " ").replace("’", " "))


def stems(text: str) -> tuple[str, ...]:
    return tuple(map(stem, words(text)))


def _table(text: str) -> dict[tuple[str, ...], list[tuple[str, tuple[str, ...], float]]]:
    """{words: [(label, stems, weight)]}, including what was typed."""
    out: dict = {}
    for line in filter(None, map(str.strip, text.splitlines())):
        exact, (keys, _, targets) = line.startswith("="), line.lstrip("=").partition(":")
        for key in keys.split(","):
            phrases = [t.strip() for t in targets.split(",")]
            out[tuple(words(key))] = [(p, stems(p), 1.0 if i == 0 else OTHER_ALIASES) for i, p in enumerate(phrases)]
            if not exact and stems(key) not in [stems(p) for p in phrases]:
                out[tuple(words(key))].append((key.strip(), stems(key), 1.0))
    return out


ALIASES, MODIFIERS = _table(_ALIASES), _table(_MODIFIERS)


class Wanted(NamedTuple):
    """One thing the question asks for: any of ``phrases`` (label, stems, weight) satisfies it."""
    phrases: list[tuple[str, tuple[str, ...], float]]
    modifier: bool = False
    known: bool = False  # came from ALIASES


def parse(query: str) -> tuple[list[Wanted], list[tuple[str, tuple[str, ...]]]]:
    """Split a question into the things it asks for, plus pairs of neighboring words."""
    # A course code is looked up, not searched for. The "|" keeps the words around it from becoming neighbors.
    wanted, pairs, seen = [], [], set()
    for part in re.split(r"[|.;:!?,()]+", _CODE.sub("|", query)):
        ws, i, previous = words(part), 0, None
        while i < len(ws):
            for n in (4, 3, 2, 1):
                key = tuple(ws[i:i + n])
                if len(key) == n and (key in ALIASES or key in MODIFIERS):
                    break
            else:
                n, key = 1, (ws[i],)
            table = MODIFIERS if key in MODIFIERS else ALIASES
            if key in table:
                item, previous = Wanted(table[key], table is MODIFIERS, table is ALIASES), None
            elif ws[i] in _STOP or ws[i].isdigit() or len(ws[i]) < 2 or re.fullmatch(r"\d+(am|pm)", ws[i]):
                item = previous = None
            else:
                item = Wanted([(ws[i], (stem(ws[i]),), 1.0)])
                if previous:
                    pairs.append((f"{previous} {ws[i]}", (stem(previous), stem(ws[i]))))
                previous = ws[i]
            if item and item.phrases[0][1] not in seen:
                seen.add(item.phrases[0][1])
                wanted.append(item)
            i += n
    if wanted and all(w.modifier for w in wanted):
        wanted = [w._replace(modifier=False) for w in wanted]
    return wanted, pairs


def has_topic(text: str) -> bool:
    """Whether the text names something to search for, beyond how the course is taught."""
    return any(not w.modifier for w in parse(text)[0]) and not only_modifiers(text)


def only_modifiers(text: str) -> bool:
    found = parse(text)[0]
    return bool(found) and all(w.phrases[0][0] in {t[0][0] for t in MODIFIERS.values()} for w in found)


# --------------------------------------------------------------------------- the index

Allowed = Union[Container[str], Callable[[str], bool], None]


class Retriever:
    """Topic search over a term's undergraduate courses. Read-only once built, so threads can share it."""

    def __init__(self, catalog: Catalog, source: str = "GT catalog"):
        self.source = source
        self.docs: dict[str, tuple[tuple[tuple[str, ...], float], ...]] = {}  # course -> ((stems, weight) per field)
        self.length: dict[str, float] = {}
        self.postings: dict[str, set[str]] = defaultdict(set)
        self.generic: set[str] = set()
        twins = defaultdict(list)
        for code, off in catalog.offerings.items():
            subject, _, number = code.partition(" ")
            if not "1000" <= number[:4] < "5000" or subject == "UCGA" or number.endswith("R"):
                # UCGA is cross-enrollment at other schools; R is a lecture's recitation
                continue
            if _GENERIC.search(off.title):
                self.generic.add(code)
            about = [s for s in re.split(r"(?<=[.;])\s+", off.description) if not _CREDIT_RULE.search(s)]
            fields = ((stems(off.title), TITLE_WEIGHT), (stems(" ".join(about)), 1.0), (stems(_SUBJECTS.get(subject, "")), SUBJECT_WEIGHT))
            self.docs[code] = fields
            self.length[code] = sum(len(s) * w for s, w in fields)
            for s, _ in fields:
                for w in s:
                    self.postings[w].add(code)
            if len(fields[1][0]) >= 8 and code not in self.generic:
                twins[frozenset(fields[0][0])].append(code)
        self.postings = dict(self.postings)
        self.mean_length = sum(self.length.values()) / max(1, len(self.length)) or 1.0
        self._twins = {c: [o for o in group if o != c and self._alike(c, o)] for group in twins.values() if len(group) > 1 for c in group}

    def _alike(self, a: str, b: str) -> bool:
        x, y = set(self.docs[a][1][0]), set(self.docs[b][1][0])
        return len(x & y) >= 0.88 * len(x | y)

    def same_course(self, code: str) -> list[str]:
        """The same course under other departments' codes (CS 3751 and PSYC 3751): same title words, near-identical description."""
        return self._twins.get(code, [])

    def _idf(self, matches: int) -> float:
        return math.log(1 + (len(self.docs) - matches + 0.5) / (matches + 0.5))

    def _bm25(self, phrase: tuple[str, ...]) -> dict[str, float]:
        """Scores for the courses containing the phrase, words side by side."""
        codes = set.intersection(*(self.postings.get(w, set()) for w in phrase)) if phrase else set()
        tf, n = Counter(), len(phrase)
        for c in codes:
            count = sum(weight * sum(s[i:i + n] == phrase for i in range(len(s) - n + 1)) for s, weight in self.docs[c])
            if count:
                tf[c] = count
        idf = self._idf(len(tf))
        return {c: idf * f * (K1 + 1) / (f + K1 * (1 - B + B * self.length[c] / self.mean_length)) for c, f in tf.items()}

    def search(self, query: str, *, allowed: Allowed = None, boost: Optional[Mapping[str, float]] = None, k: int = 8) -> list[dict]:
        """Up to k courses about the query, best first: [{"course", "score", "matched"}]. Can be empty.

        ``allowed`` (a collection, or a function of the code) drops courses without loosening the relevance cutoff.
        ``boost`` multiplies the scores of courses that are already relevant, e.g. {"CS 4725": 1.2}.
        """
        wanted, pairs = parse(query)
        scores, covered, why, total = Counter(), Counter(), defaultdict(list), 0.0
        for item in wanted:
            hits = [(label, weight, self._bm25(phrase)) for label, phrase, weight in item.phrases]
            found = {c for _, _, h in hits for c in h}
            rarity = min((self._idf(len(h)) for _, _, h in hits if h), default=self._idf(0))
            rarity *= 0 if item.modifier else ALIAS_COVERAGE if item.known else 1
            total += rarity
            for c in found:
                parts = sorted(((h[c] * weight, label) for label, weight, h in hits if c in h), reverse=True)
                # related phrases often describe the same evidence, so they add less than separate words would
                scores[c] += (MODIFIER_WEIGHT if item.modifier else 1) * (parts[0][0] + 0.3 * sum(p for p, _ in parts[1:]))
                covered[c] += rarity
                why[c] += [label for _, label in parts[:3]]
        for label, phrase in pairs:
            for c, s in self._bm25(phrase).items():
                scores[c] += PHRASE_WEIGHT * s
                why[c].insert(0, label)
        relevant = {c: s * (GENERIC_WEIGHT if c in self.generic else 1) for c, s in scores.items() if covered[c] and covered[c] >= MIN_COVERAGE * total}
        best = max(relevant.values(), default=0)
        boosted = {c: s * (boost or {}).get(c, 1.0) for c, s in relevant.items() if s >= MIN_OF_BEST * best}
        ok = allowed if callable(allowed) else (lambda c: allowed is None or c in allowed)
        out: list[dict] = []
        for c in sorted(boosted, key=lambda c: (-boosted[c], c)):
            if len(out) >= k:
                break
            if ok(c):
                out.append({"course": c, "score": round(boosted[c], 3), "matched": ", ".join(dict.fromkeys(why[c]))})
        return out


# --------------------------------------------------------------------------- one index per catalog

_cache: "weakref.WeakKeyDictionary[Catalog, Retriever]" = weakref.WeakKeyDictionary()
_lock = threading.Lock()


def retriever_for(catalog: Catalog) -> Retriever:
    """The catalog's retriever, built on first use and shared by all requests."""
    with _lock:
        if catalog not in _cache:
            _cache[catalog] = Retriever(catalog)
        return _cache[catalog]
