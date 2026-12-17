"""poi write: guide-shaped topics must not default to the place noun."""

from app import sites
from app.content import contentkit, poicontent


def test_guide_topic_detection():
    assert poicontent.is_guide_topic("富士山周辺キャンプ場 レンタル比較")
    assert poicontent.is_guide_topic("苗場スキー場 アクセス方法 完全ガイド")
    assert poicontent.is_guide_topic("오키나와 첫 다이빙 준비")
    assert poicontent.is_guide_topic("How to get to Naeba Ski Resort")
    assert not poicontent.is_guide_topic("하쿠바 핫포네 스키장")
    assert not poicontent.is_guide_topic("Naeba Ski Resort")


def test_resolve_forces_guide_even_if_place_category():
    with sites.use("jpfun"):
        assert poicontent.resolve_category("레저 스팟", "富士山周辺キャンプ場 レンタル比較") == "가이드"
        assert poicontent.resolve_category("", "苗場スキー場 アクセス方法 完全ガイド") == "가이드"
        assert poicontent.resolve_category("레저 스팟", "하쿠바 핫포네 스키장") == "레저 스팟"
        assert contentkit.resolve_write_category(None, "타투 OK 온천 고르는 법") == "가이드"


def test_okonsen_resolve_uses_noun():
    with sites.use("okonsen"):
        assert poicontent.resolve_category("", "하코네 유모토 온천 료칸") == "온천"
        assert poicontent.resolve_category("온천", "타투 OK 온천 고르는 법") == "가이드"


def test_english_features_drops_korean():
    f = poicontent.english_features
    assert f("돈코츠, 혼밥, 관광명소") == "tonkotsu, solo, tourist favorite"
    assert f("쇼유, 현지인맛집") == "shoyu, local gem"
    assert f("츠케멘/tsukemen, 지로계, 현지인맛식") == "tsukemen, jiro-style, local gem"
    assert f("tonkotsu, 돈코츠, Late Night") == "tonkotsu, Late Night"
    assert f("모르는태그, premium") == "premium"
    assert f("") == ""


def test_okramen_write_shop_sends_english_features(monkeypatch):
    from app.work import workers
    seen = {}
    monkeypatch.setattr(workers, "_run_okpy", lambda work, role, code, args, **kw: seen.setdefault("row", args[0]) and {"ok": True})
    monkeypatch.setattr(poicontent.snapshot, "refresh_snapshot", lambda: None)
    monkeypatch.setattr("app.money.costs.take", lambda *a, **k: None)

    class Work:
        role = "writer"
        def say(self, msg):
            pass

    row = {"name": "Kamuza", "area": "Osaka", "features": "시오, 심야, 현지인맛집"}
    with sites.use("okramen"):
        assert "English words only" in poicontent.kit().features_hint
        assert not poicontent._HANGUL.search(poicontent.kit().features_hint)
        poicontent.write_shop(Work(), row)
    assert seen["row"]["features"] == "shio, late night, local gem"
    assert row["features"] == "시오, 심야, 현지인맛집"   # caller's row untouched

    seen.clear()
    with sites.use("okonsen"):   # other sites keep their tags as they are
        poicontent.write_shop(Work(), {"name": "X", "features": "Private Bath / 가족탕"})
    assert seen["row"]["features"] == "Private Bath / 가족탕"
