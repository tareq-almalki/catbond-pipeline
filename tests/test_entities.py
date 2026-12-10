from datetime import date

from catbond.normalize.entities import (
    AliasResolver,
    bond_id_for,
    hash_id,
    valid_cusip,
    valid_isin,
)


def test_cusip_check_digit():
    assert valid_cusip("10260PAB4")  # Bowline Re 2019-1 A, from the 2022-07-31 N-PORT
    assert valid_cusip("91734PAC0")
    assert not valid_cusip("10260PAB5")
    assert not valid_cusip("000000000")
    assert valid_cusip("JK1071865")  # CINS-format code filed in the CUSIP field (check digit holds)
    assert not valid_cusip("10260PAB")
    assert not valid_cusip(None)


def test_isin_check_digit():
    assert valid_isin("US10260PAB40")
    assert valid_isin("XS2193952053")  # Azzurro Re II A
    assert not valid_isin("XS2193952054")
    assert not valid_isin("N/A")


def test_bond_id_preference_order():
    m = date(2024, 1, 17)
    assert bond_id_for("10260PAB4", "US10260PAB40", "Bowline Re 2019-1 Class A", m) == "10260PAB4"
    assert bond_id_for(None, "XS2193952053", "Azzurro Re II Class A", m) == "XS2193952053"
    hid = bond_id_for("000000000", None, "Yellowstone (Artex Segregated Account Company)", None)
    assert hid.startswith("H") and len(hid) == 13
    # The hash ignores spelling variants that name_key folds together.
    assert hash_id("Phoenician Re Ltd. 2020-1 Class A", m) == hash_id("Phoenician Re 2020-1 Class A", m)


def test_alias_resolver():
    r = AliasResolver()
    r.add("Acorn Re 2018-1 Class A", date(2021, 11, 10), "004407AA4")
    assert r.resolve("Acorn Re 2018-1 Class A", date(2021, 11, 10)) == ("004407AA4", "alias")
    assert r.resolve("Acorn Re Ltd 2018-1 Class A", None) == ("004407AA4", "name")
    assert r.resolve("Unknown Re 2030-1", None) == (None, "none")
