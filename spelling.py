"""British / American spelling pairs.

Two uses in the corrector:
- a word is never "corrected" into its other spelling (colour <-> color), in
  either mode: that is a choice, not a typo;
- typo fixes come out in the spelling the user picked ("colpur" -> colour or
  color). Both spellings' evidence counts for the chosen one; before, the two
  split the vote (colour 0.51 / color 0.48) and neither got fixed.

Only unambiguous pairs are mapped. Pairs where one form is also a different
word (meter the device, tire the verb, check, program, story) are only kept
apart, never mapped.
"""

# -our / -or
_OUR = "arbo ardo armo behavio cando clamo colo demeano endeavo favo fervo flavo harbo hono humo labo neighbo odo parlo rumo savo splendo succo tumo valo vapo vigo".split()
_OUR_SUF = ["", "s", "ed", "ing", "ings", "ite", "ites", "ful", "fully", "less", "able", "ably",
            "er", "ers", "hood", "hoods", "ly", "y", "al", "ally", "ist", "ists"]
# -re / -er
_RE = "cent theat lit fib calib sab somb spect lust meag och mit scept sepulch".split()
_RE_SUF = [("re", "er"), ("res", "ers"), ("red", "ered"), ("ring", "ering"), ("repiece", "erpiece")]
# -ise / -ize (only stems where American English uses -ize; advise, surprise... are -ise in both)
_ISE = """agon antagon apolog author bapt brutal capital categor central character civil colon
crystall custom demoral digit dramat econom emphas energ equal evangel fantas fertil final formal
general glamor global harmon hospital human hypnot ideal immun initial internal italic item jeopard
legal legitim liberal local magnet marginal material maxim memor mesmer metabol minim mobil modern
moistur monopol motor national natural neutral normal optim organ ostrac oxid pasteur patron penal
personal plagiar polar popular pressur priorit privat public random rational real recogn reorgan
revolution sanit scandal scrutin sensit serial social special stabil standard steril stigmat
subsid summar symbol sympath synchron terror theor trivial union urban util vandal vapor verbal
victim visual vocal western woman galvan""".split()
_ISE_SUF = [("ise", "ize"), ("ised", "ized"), ("ises", "izes"), ("ising", "izing"), ("isation", "ization"),
            ("isations", "izations"), ("iser", "izer"), ("isers", "izers")]
# -yse / -yze ("analyses" is also the plural of analysis, so no -yses)
_YSE = "anal paral catal dial electrol hydrol".split()
_YSE_SUF = [("yse", "yze"), ("ysed", "yzed"), ("ysing", "yzing"), ("yser", "yzer"), ("ysers", "yzers")]
# doubled l before a suffix
_LL = """travel cancel label model fuel level signal counsel marvel quarrel total tunnel channel dial
duel equal funnel grovel jewel libel marshal panel pedal pencil rival shovel shrivel snorkel spiral
swivel towel unravel yodel initial gravel revel bevel chisel enamel kennel refuel cudgel barrel
dishevel gambol imperil""".split()
_LL_SUF = [("led", "ed"), ("ling", "ing"), ("ler", "er"), ("lers", "ers"), ("lor", "or"), ("lors", "ors"),
           ("lous", "ous"), ("list", "ist"), ("lists", "ists")]
# whole words (uk, us), unambiguous
_PAIRS = """
defence defense defences defenses defenceless defenseless offence offense offences offenses
pretence pretense pretences pretenses catalogue catalog catalogues catalogs catalogued cataloged
practised practiced practising practicing
woollen woolen jewellery jewelry enrol enroll enrols enrolls enrolment enrollment enrolments enrollments
fulfil fulfill fulfils fulfills fulfilment fulfillment skilful skillful skilfully skillfully wilful willful
wilfully willfully instalment installment instalments installments distil distill instil instill
anaemia anemia anaemic anemic anaesthetic anesthetic anaesthetics anesthetics anaesthesia anesthesia
paediatric pediatric paediatrician pediatrician paediatricians pediatricians encyclopaedia encyclopedia
haemorrhage hemorrhage haemoglobin hemoglobin leukaemia leukemia oestrogen estrogen foetus fetus
foetal fetal diarrhoea diarrhea orthopaedic orthopedic oesophagus esophagus gynaecology gynecology
gynaecologist gynecologist manoeuvre maneuver manoeuvres maneuvers manoeuvred maneuvered
manoeuvring maneuvering manoeuvrable maneuverable
worshipped worshiped worshipping worshiping worshipper worshiper worshippers worshipers
grey gray greyish grayish aluminium aluminum plough plow ploughs plows
ploughed plowed ploughing plowing sceptical skeptical sceptic skeptic sceptics skeptics
scepticism skepticism pyjamas pajamas moustache mustache moustaches mustaches mould mold moulds molds
moulded molded mouldy moldy moulding molding smoulder smolder smouldering smoldering smouldered smoldered
cosy cozy cosier cozier ageing aging judgement judgment judgements judgments acknowledgement
acknowledgment acknowledgements acknowledgments artefact artifact artefacts artifacts sulphur sulfur
"""
# kept apart, never mapped: one form is also a different word, or both are fine British
_KEEP = """
metre meter metres meters tyre tire tyres tires cheque check cheques checks programme program
programmes programs storey story storeys stories draught draft draughts drafts kerb curb
licence license licences licenses practise practice practises practices dialogue dialog dialogues dialogs
analogue analog prologue prolog monologue monolog epilogue epilog rigour rigor axe ax mum mom
doughnut donut learnt learned spelt spelled dreamt dreamed burnt burned leapt leaped spoilt spoiled
whilst while amongst among towards toward
"""


def _pairs(words):
    w = words.split()
    return list(zip(w[0::2], w[1::2]))


def _generated():
    out = []
    for s in _OUR:
        out += [(s + "ur" + x, s + "r" + x) for x in _OUR_SUF]
    out += [(s + a, s + b) for s in _RE for a, b in _RE_SUF]
    out += [(s + a, s + b) for s in _ISE for a, b in _ISE_SUF]
    out += [(s + a, s + b) for s in _YSE for a, b in _YSE_SUF]
    out += [(s + a, s + b) for s in _LL for a, b in _LL_SUF]
    return out


class Spelling:
    def __init__(self, vocab):
        """vocab: the corrector's vocabulary (only pairs whose two forms are both
        in it are mapped; every listed pair is kept apart)."""
        mapped = [(uk, us) for uk, us in _generated() + _pairs(_PAIRS) if uk != us]
        kept = _pairs(_KEEP)
        self.twins = {}
        for uk, us in mapped + kept:
            self.twins.setdefault(uk, set()).add(us)
            self.twins.setdefault(us, set()).add(uk)
        self.to_uk, self.to_us = {}, {}
        for uk, us in mapped:
            if uk in vocab and us in vocab:
                self.to_uk[us] = uk
                self.to_us[uk] = us

    def is_twin(self, typed, word):
        return word in self.twins.get(typed, ())

    def prefer(self, word, british):
        return (self.to_uk if british else self.to_us).get(word, word)

    def lm_word(self, word):
        """The language model's data is mostly American: score British forms as their twin."""
        return self.to_us.get(word, word)
