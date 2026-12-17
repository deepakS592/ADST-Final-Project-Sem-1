from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_historical_backtesting_controls_are_removed_from_page_bottom():
    template = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'id="history-panel"' not in template
    assert 'id="historical-season"' not in template
    assert 'id="historical-event"' not in template
    assert 'id="historical-driver"' not in template


def test_main_strategy_console_supports_completed_race_strategy_view():
    template = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    server = (ROOT / "app.py").read_text(encoding="utf-8")
    assert 'id="predict-button"' in template
    assert "state.predictionState === 'COMPLETED'" in script
    assert "VIEW HISTORICAL STRATEGY" in script
    assert "'/api/historical-strategy'" in script
    assert '@application.post("/api/historical-strategy")' in server
    assert 'id="results"' in template
    assert template.index('id="results"') < template.index('class="workspace-grid"')


def test_operational_cards_flow_below_track_analysis_to_remove_tall_sidebar_gap():
    css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
    assert ".workspace-grid { display: grid; grid-template-columns: minmax(0, 1fr);" in css
    assert ".workspace-rail { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));" in css
