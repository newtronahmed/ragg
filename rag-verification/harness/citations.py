"""Citation verification the spec lacks: parse [Source N] markers, check they exist, flag uncited sentences, prune uncited sources."""
import re
CIT = re.compile(r"\[Source\s+(\d+)\]")
REFUSALS = ("unable to answer",)

def split_sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\[])", text.strip()) if s.strip()]

def verify(answer, n_sources):
    sents = split_sentences(answer)
    refusal = any(r in answer.lower() for r in REFUSALS)
    cited, invalid, uncited = set(), set(), []
    for s in sents:
        ids = {int(i) for i in CIT.findall(s)}
        bad = {i for i in ids if not 1 <= i <= n_sources}
        invalid |= bad; cited |= ids - bad
        if not ids and not refusal and len(s.split()) > 3:
            uncited.append(s)
    return {"refusal": refusal, "cited_sources": sorted(cited), "invalid_citations": sorted(invalid),
            "uncited_sentences": uncited, "sentences": len(sents),
            "citation_coverage": (len(sents) - len(uncited)) / max(len(sents), 1),
            "pass": refusal or (not invalid and not uncited and bool(cited))}
