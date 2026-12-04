"""Customer overview lists every ClearTract catalog, including a zero."""

from types import SimpleNamespace

from app.eqms.modules.customer_profiles.service import customer_sku_breakdown


def test_customer_overview_lists_all_five_catalogs_and_maps_item_codes():
    entry = SimpleNamespace(
        sku="22000101003",
        quantity=1,
        lines=[
            SimpleNamespace(sku="22000101003", quantity=1),
            SimpleNamespace(sku="211810SPT", quantity=4),
        ],
    )
    rows = customer_sku_breakdown([entry])
    assert [row["sku"] for row in rows[:5]] == [
        "211410SPT",
        "211610SPT",
        "211810SPT",
        "212010SPT",
        "212210SPT",
    ]
    by_sku = {row["sku"]: row["units"] for row in rows}
    assert by_sku["211410SPT"] == 0
    assert by_sku["211610SPT"] == 0
    assert by_sku["211810SPT"] == 4
    assert by_sku["212010SPT"] == 1
    assert by_sku["212210SPT"] == 0
