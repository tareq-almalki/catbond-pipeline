from catbond.normalize.names import clean_text, name_key, split_class


def test_split_class():
    assert split_class("Acorn Re 2018-1 Class A") == ("Acorn Re 2018-1", "A")
    assert split_class("IBRD CAR 118-Class A") == ("IBRD CAR 118", "A")
    assert split_class("Kilimanjaro III Re 2019-1 Class\xa0A-1") == ("Kilimanjaro III Re 2019-1", "A-1")
    assert split_class("Residential Re 2016-I Class 10") == ("Residential Re 2016-I", "10")
    assert split_class("Resilience Re Series 1711A") == ("Resilience Re Series 1711A", None)


def test_name_key_merges_spelling_variants():
    assert name_key("Phoenician Re Ltd. 2020-1 Class A") == name_key("Phoenician Re 2020-1 Class A")
    assert name_key("IBRD CAR 118-Class A") == name_key("IBRD CAR 118 Class A")
    assert name_key("Bowline 2018-1 Class A") == name_key("Bowline Re 2018-1 Class A")
    assert name_key("Matterhorn Re Ltd SR2022-1 Class A") == "MATTERHORN SR2022-1 A"
    assert name_key("Ursa Re 2019-1 Class C") != name_key("Ursa Re II 2019-1 Class C")


def test_clean_text_fixes_cp1252_controls():
    assert clean_text("Fund\x92s\xa0Adviser  \x97") == "Fund's Adviser —"
