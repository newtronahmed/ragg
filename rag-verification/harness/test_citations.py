from citations import verify
def test_ok():
    r = verify("The fee is 5% [Source 1]. Payment is due in 30 days [Source 2].", 5)
    assert r["pass"] and r["cited_sources"] == [1, 2]
def test_invalid_id():
    assert verify("The fee is 5% [Source 9].", 5)["invalid_citations"] == [9]
def test_uncited_sentence():
    r = verify("The fee is 5% [Source 1]. The vendor also waives all liability for gross negligence.", 5)
    assert not r["pass"] and len(r["uncited_sentences"]) == 1
def test_refusal_passes():
    assert verify("I am unable to answer this question based on the available documentation.", 5)["pass"]
def test_no_citations():
    assert not verify("The fee is five percent and due in thirty days.", 5)["pass"]
