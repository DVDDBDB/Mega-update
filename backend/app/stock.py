"""Stock movements driven by documents (tax invoices) and audits."""
import re

from .db import db, next_number
from .security import new_id, now_iso
from .utils import admin_ids, log, notify


async def markup_percent() -> float:
    s = await db.settings.find_one({"_id": "app"}) or {}
    return float((s.get("pricing") or {}).get("markup_percent", 40))


async def find_product(product_id: str = "", name: str = ""):
    if product_id:
        p = await db.products.find_one({"id": product_id}, {"_id": 0})
        if p:
            return p
    if name and name.strip():
        rx = f"^{re.escape(name.strip())}$"
        p = await db.products.find_one({"name": {"$regex": rx, "$options": "i"}}, {"_id": 0})
        if p:
            return p
        return await db.products.find_one({"sku": {"$regex": rx, "$options": "i"}}, {"_id": 0})
    return None


async def ensure_inventory_row(product: dict, supplier: str = "", qty: float = 0) -> dict:
    inv = await db.inventory.find_one({"product_id": product["id"]}, {"_id": 0})
    if inv:
        return inv
    row = {
        "id": new_id(), "product_id": product["id"], "product_name": product.get("name"),
        "sku": product.get("sku"), "category": product.get("category", "Other Products"),
        "barcode": product.get("barcode", ""), "qty": qty, "reserved": 0,
        "min_stock": product.get("min_stock", 5), "purchase_cost": product.get("purchase_cost", 0),
        "selling_price": product.get("selling_price", 0), "supplier": supplier,
        "created_at": now_iso(), "updated_at": now_iso(),
    }
    await db.inventory.insert_one(dict(row))
    return row


async def create_product_auto(user: dict, name: str, price: float = 0, tax_rate: float = 18,
                              uom: str = "Nos", category: str = "Other Products",
                              note: str = "", cost: float = None) -> dict:
    """Create a catalogue entry for a product nobody had added yet."""
    category = (category or "Other Products").strip() or "Other Products"
    if not await db.categories.find_one({"name": category}):
        await db.categories.insert_one({"id": new_id(), "name": category, "active": True,
                                        "created_at": now_iso()})
    base = "".join(c for c in (name or "PROD").upper() if c.isalnum())[:6] or "PROD"
    sku, i = base, 1
    while await db.products.find_one({"sku": sku}):
        i += 1
        sku = f"{base}{i}"
    mk = await markup_percent()
    purchase = cost if cost is not None else round(float(price or 0) / (1 + mk / 100), 2)
    product = {
        "id": new_id(), "name": name, "sku": sku, "category": category,
        "description": note or "Auto-created by the system", "purchase_cost": purchase,
        "selling_price": float(price or 0) or round(purchase * (1 + mk / 100)),
        "tax_rate": tax_rate, "uom": uom or "Nos", "min_stock": 5,
        "barcode": f"890{abs(hash(sku)) % 10000000000:010d}", "image": "", "active": True,
        "auto_created": True, "created_at": now_iso(), "created_by": user.get("name"),
    }
    await db.products.insert_one(dict(product))
    await ensure_inventory_row(product)
    return product


async def record_move(user: dict, product: dict, direction: str, qty: float, reason: str,
                      reference: str = "", supplier: str = "", extra: dict = None) -> dict:
    """Apply a stock movement. Stock out is allowed to go negative on purpose."""
    inv = await ensure_inventory_row(product, supplier)
    prev = float(inv.get("qty") or 0)
    new_qty = round(prev + (qty if direction == "in" else -qty), 3)
    await db.inventory.update_one({"product_id": product["id"]}, {"$set": {
        "qty": new_qty, "updated_at": now_iso(),
        **({"supplier": supplier} if supplier else {})}})
    move = {
        "id": new_id(), "number": await next_number("stock"), "product_id": product["id"],
        "product_name": product.get("name"), "sku": product.get("sku"), "direction": direction,
        "qty": qty, "reason": reason, "reference": reference, "supplier": supplier,
        "prev_qty": prev, "new_qty": new_qty, "staff": user.get("name"), "staff_id": user.get("id"),
        "created_at": now_iso(), **(extra or {}),
    }
    await db.stock_moves.insert_one(dict(move))
    return move


async def stock_out_for_invoice(user: dict, invoice: dict) -> dict:
    """Every tax invoice takes its goods out of stock. Products that were never
    added to the catalogue are created on the spot and go negative."""
    created, negatives, count = [], [], 0
    for it in invoice.get("items") or []:
        qty = float(it.get("qty") or 0)
        name = (it.get("name") or "").strip()
        if qty <= 0 or not name or it.get("no_stock"):
            continue
        product = await find_product(it.get("product_id") or "", name)
        if not product:
            product = await create_product_auto(
                user, name, price=float(it.get("price") or 0),
                tax_rate=float(it.get("tax_rate") or 18),
                note=f"Auto-created from invoice {invoice.get('number')}")
            created.append(product["name"])
            await log(user, "create", "inventory",
                      f"Auto-created product {product['name']} from invoice {invoice.get('number')}",
                      product["sku"])
        move = await record_move(
            user, product, "out", qty, "Dispatched against invoice",
            reference=invoice.get("number", ""),
            extra={"invoice_id": invoice.get("id"), "auto_created_product": product["name"] in created})
        count += 1
        if move["new_qty"] < 0:
            negatives.append({"name": product["name"], "sku": product["sku"], "qty": move["new_qty"]})

    targets = list({*(await admin_ids()), invoice.get("created_by")})
    if created:
        await notify(targets, "New products created from an invoice",
                     f"{invoice.get('number')} had {len(created)} product(s) that were not in the "
                     f"catalogue: {', '.join(created)}. They were added with negative stock - "
                     f"please receive the purchase and correct the details.",
                     "warning", "/app/inventory")
    if negatives:
        await notify(targets, "Negative stock after invoicing",
                     f"{invoice.get('number')} pushed {len(negatives)} product(s) below zero: " +
                     ", ".join(f"{n['name']} ({n['qty']})" for n in negatives),
                     "danger", "/app/inventory")
    if count:
        await log(user, "stock", "inventory",
                  f"Stock out of {count} product line(s) against invoice {invoice.get('number')}",
                  invoice.get("number"))
        await db.invoices.update_one({"id": invoice.get("id")}, {"$set": {
            "stock_out_at": now_iso(), "stock_out_lines": count,
            "auto_created_products": created}})
    return {"lines": count, "created_products": created, "negative": negatives}
