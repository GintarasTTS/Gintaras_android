# -*- coding: utf-8 -*-
# Multi-word / number synthesizer using the BIT-EXACT gen_synth back-end (DLL-free). Renders each CLAUSE (text
# between punctuation) as ONE continuous build_plan_phase2 stream -- the engine's per-epoch se8 contour carries
# CONTINUOUSLY across the whole clause (one declination, the phrase-final fall at the end), NOT a fall per word
# (which sounded like separate utterances). Words inside a clause join flush (no inter-word silence, as the
# engine does). Punctuation -> a pause. Digits -> lt_number words. say.py's flat-per-phone TD-PSOLA is retired.
import os, sys, struct, wave, re
from . import planbuilder as PF
from . import backend as GS
from . import numerals as LN
from . import symbols as SY
from . import boost as BO

SR = 22050
# Engine-measured silences (tts_cli, natural rate, gap between 'labas' and 'rytas'): word gap 662 samples,
# comma 1320, . ; : ! ? 10581, EVERY dash (— – -) 1323 (== comma, NOT a sentence break); NO extra lead/tail
# beyond the render's own thr/5-ms tail. Each clause render already ENDS with that 662-sample engine tail, so
# PAUSE holds only the REMAINDER (1320-662=658 ~ 0.03s; 10581-662=9919 ~ 0.45s). The old 0.04/0.22 lead/tail
# and 0.20-0.36 pauses padded every screen-reader chunk and read audibly slower than the original SAPI4 voice.
# NOTE (2026-06-19): re-measured the real hlas.dll vs an earlier mistaken "em dash 11240" -- the engine gives
# the em dash a COMMA-length pause (1323), not a sentence break, so "—" is 0.03 (was a wrong 0.48).
LEAD, TAIL = 0.0, 0.0
PAUSE = {",": 0.03, ";": 0.45, ":": 0.45, ".": 0.45, "!": 0.45, "?": 0.45, "—": 0.03}


def _sil(sec):
    return [0] * int(sec * SR)


_SPELL_GAP = 0.05               # gap between discretely-spelled letters (s)


def _is_letter_token(word):
    """True if `word` is a LETTER being typed/spelled: a SINGLE alphabetic character (a/A/x/ą...), OR a vowelless
    abbreviation (cd/lt/www). NOT a normal multi-letter word (it has a vowel). Used to detect 'spell mode' (every
    token a letter) so capitals can be pitch-raised and each letter rendered discretely."""
    if not word:
        return False
    if len(word) == 1 and word.isalpha():
        return True
    try:
        from . import transcribe
        return transcribe._spell_out(word) is not None         # vowelless abbreviation (cd/lt/www)
    except Exception:
        return False


def synth_text_stream(text, rate=None, pitch=None, capital_pitch=True,
                      read_emoji=None, read_cyrillic=None, read_latvian=None, read_punctuation=None,
                      boost_milli=None):
    """Streaming core: yields the SAME audio as synth_text, but one clause/pause chunk at a time, AS SOON AS
    each is synthesized -- so a caller can start playing after the FIRST clause instead of after the whole
    text (the long-text first-audio lag). Concatenating every yielded chunk is byte-identical to synth_text's
    return value; only WHEN bytes become available changes. Yields plain int16-sample lists.

    boost_milli (int permille 1000..2000; None / 1000 = off) adds speed ABOVE the engine's own maximum:
    each clause body is time-stretched with Sonic and each pure-silence chunk is shortened (boost.py).
    At 1000 every chunk is yielded untouched, so the output stays byte-identical."""
    text = SY.expand(text, read_emoji=read_emoji, read_cyrillic=read_cyrillic,
                     read_latvian=read_latvian,         # emoji / Cyrillic / Latvian -> spoken Lithuanian
                     read_punctuation=read_punctuation)  # punctuation: SKIPPED by default (the screen
                                                         # reader's own punctuation setting names it)
    text = LN.expand_text(text)                                  # digits -> numeral words
    # Synthetic pause scale: the engine scales ALL its silences with the rate (duration ~ a1), so our own
    # LEAD/TAIL/clause pauses must follow -- a fast rate with fixed 0.2-0.36s pauses is what made fast NVDA
    # reading feel slower than the original SAPI4 voice. rate=None -> 1.0 (natural, unchanged).
    pf = 1.0 if rate is None else GS.rate_thr(rate) / 150.0
    bm = BO.clamp_boost(boost_milli)   # speed boost above rate 100 (1000 = off -> byte-identical)
    if LEAD:
        yield BO.shorten_silence(list(_sil(LEAD * pf)), bm)
    # split into (clause, following-delimiter) pairs so a clause ending in '?' gets the QUESTION RISE contour
    parts = re.split(r"([.,;:!?—])", text)
    for k in range(0, len(parts), 2):
        clause = parts[k].strip()
        delim = parts[k + 1] if k + 1 < len(parts) else ""
        if clause:
            toks = clause.split()
            out = []
            # SPELL MODE: every token is a spelled letter/abbreviation (typing letter-by-letter). Render each
            # DISCRETELY (a small gap between letters). Case is NOT pitch-distinguished: the screen reader has
            # its own capital-letter setting, so the engine renders a capital at the SAME pitch as lowercase
            # (capital_pitch only gates whether spelling is discrete). Normal prose (any non-spelled token)
            # falls through to the continuous phrase path.
            if capital_pitch and toks and all(_is_letter_token(t) for t in toks):
                for ti, t in enumerate(toks):
                    lp = pitch
                    try:
                        out += list(GS.synthesize(PF.build_plan_phase2(t, rate=rate, pitch=lp),
                                                  rate=rate, pitch=lp))
                        if ti < len(toks) - 1:            # gap BETWEEN letters only: a lone letter/word
                            out += _sil(_SPELL_GAP * pf)  # ('o', 'į') ends like the DLL (2026-12-18)
                    except Exception:
                        pass
            else:
                question = (delim == "?")                        # terminal yes/no-question rise on '?'
                try:
                    # PER-WORD se8 contour (cont.48): each word its own fall, phrase-final word base 6.
                    # rate+pitch go into the BUILDER too: the s94 seed and the se8 arm samples must sit on
                    # the actual epoch schedule (both shift it).
                    out += list(GS.synthesize(PF.build_plan_phrase(clause, question=question,
                                                                   rate=rate, pitch=pitch),
                                              rate=rate, pitch=pitch))
                except Exception:
                    # ONE unbuildable word must not silence the whole line (the old per-clause swallow
                    # made any failing word eat its entire sentence): retry word by word, dropping only
                    # the word(s) that actually fail.
                    for t in toks:
                        try:
                            out += list(GS.synthesize(PF.build_plan_phase2(t, rate=rate, pitch=pitch),
                                                      rate=rate, pitch=pitch))
                            out += _sil(0.02 * pf)
                        except Exception:
                            pass
            yield BO.stretch_body(out, bm)                   # clause body (Sonic when boosted), as soon as ready
        if delim:
            yield BO.shorten_silence(_sil(PAUSE.get(delim, 0.12) * pf), bm)   # inter-clause pause
    if TAIL:
        yield BO.shorten_silence(list(_sil(TAIL * pf)), bm)


def synth_text(text, rate=None, pitch=None, capital_pitch=True,
               read_emoji=None, read_cyrillic=None, read_latvian=None, read_punctuation=None,
               boost_milli=None):
    """Whole-text synth: the concatenation of synth_text_stream's chunks (byte-identical to the prior
    accumulating implementation)."""
    out = []
    for chunk in synth_text_stream(text, rate=rate, pitch=pitch, capital_pitch=capital_pitch,
                                   read_emoji=read_emoji, read_cyrillic=read_cyrillic,
                                   read_latvian=read_latvian, read_punctuation=read_punctuation,
                                   boost_milli=boost_milli):
        out += chunk
    return out
