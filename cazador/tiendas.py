"""Lectores de cada tienda. Cada uno devuelve una lista de Producto."""
from __future__ import annotations

import html
import json
import re
import time
from typing import Callable, Iterable

import requests

from .nucleo import Producto

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0 Safari/537.36"
)
DETALLE: list[str] = []  # notas por categoría, para el reporte de prueba


def nota(txt: str) -> None:
    print(txt)
    DETALLE.append(txt)


SES = requests.Session()
SES.headers.update({"User-Agent": UA, "Accept-Language": "es-UY,es;q=0.9"})


def _get(url: str, **kw) -> requests.Response:
    for intento in range(3):
        try:
            r = SES.get(url, timeout=30, **kw)
            if r.status_code < 500:
                return r
        except requests.RequestException:
            if intento == 2:
                raise
        time.sleep(2 + intento * 3)
    return r


def numero(txt: str) -> float:
    """'7.080' -> 7080 ; '439,00' -> 439.0 ; '1.299,50' -> 1299.5"""
    txt = txt.strip().replace("\xa0", "")
    if "," in txt:
        txt = txt.replace(".", "").replace(",", ".")
    else:
        txt = txt.replace(".", "")
    return float(txt or 0)


def moneda(sim: str) -> str:
    return "USD" if re.search(r"USD|U\$S|US\$", sim, re.I) else "UYU"


# ---------------------------------------------------------------- Fenicio
# (ZonaTecno, AMV Store, Tienda Soy Santander)
_IT = re.compile(r"<div class='it [^']*' data-disp='(\d)' data-codProd='([^']+)' data-codVar='([^']+)'")


def _fenicio_pagina(texto: str, tienda: str) -> list[Producto]:
    prods = []
    cortes = [m.start() for m in _IT.finditer(texto)] + [len(texto)]
    for i, m in enumerate(_IT.finditer(texto)):
        bloque = texto[m.start(): cortes[i + 1]]
        disp, cod, var = m.groups()
        a = re.search(r'<a class="tit" href="([^"]+)" title="([^"]*)"', bloque)
        venta = re.search(
            r'class="precio venta"><span class="sim">([^<]*)</span>\s*<span class="monto">([^<]*)<',
            bloque,
        )
        if not a or not venta:
            continue
        lista = re.search(
            r'class="precio lista"><span class="sim">[^<]*</span>\s*<span class="monto">([^<]*)<',
            bloque,
        )
        precio = numero(venta.group(2))
        prods.append(
            Producto(
                tienda=tienda,
                id=f"{cod}-{var}",
                nombre=html.unescape(a.group(2)),
                precio=precio,
                moneda=moneda(venta.group(1)),
                url=a.group(1),
                precio_lista=numero(lista.group(1)) if lista else None,
                disponible=disp == "1",
            )
        )
    return prods


def fenicio(tienda: str, base: str, categorias: Iterable[str], max_paginas: int = 120) -> list[Producto]:
    vistos: dict[str, Producto] = {}
    for cat in categorias:
        total = None
        for pag in range(1, max_paginas + 1):
            url = f"{base}/{cat}?js=1&pag={pag}"
            r = _get(url)
            if r.status_code != 200:
                nota(f"  [{tienda}] {cat} pág {pag}: HTTP {r.status_code}")
                break
            if total is None:
                t = re.search(r'data-total="(\d+)"', r.text)
                total = int(t.group(1)) if t else 0
            nuevos = _fenicio_pagina(r.text, tienda)
            if not nuevos:
                break
            for p in nuevos:
                vistos[p.clave] = p
            if pag * 12 >= (total or 0):
                break
        nota(f"  [{tienda}] {cat}: {total} declarados")
    return list(vistos.values())


# ---------------------------------------------------------------- Shopify (Cover Company)
def shopify(tienda: str, base: str, moneda_tienda: str = "UYU") -> list[Producto]:
    prods = []
    for pag in range(1, 60):
        r = _get(f"{base}/products.json?limit=250&page={pag}")
        if r.status_code != 200:
            nota(f"  [{tienda}] pág {pag}: HTTP {r.status_code}")
            break
        lote = r.json().get("products", [])
        if not lote:
            break
        for pr in lote:
            for v in pr.get("variants", []):
                nombre = pr["title"] + ("" if v.get("title") in (None, "Default Title") else f" - {v['title']}")
                lista = float(v["compare_at_price"]) if v.get("compare_at_price") else None
                prods.append(
                    Producto(
                        tienda=tienda,
                        id=str(v["id"]),
                        nombre=nombre,
                        precio=float(v["price"]),
                        moneda=moneda_tienda,
                        url=f"{base}/products/{pr['handle']}?variant={v['id']}",
                        precio_lista=lista,
                        disponible=bool(v.get("available", True)),
                    )
                )
    return prods


# ---------------------------------------------------------------- VTEX FastStore (Tata / Multiahorro Hogar)
_FS_QUERY = "https://www.tata.com.uy/api/graphql"


def faststore(tienda: str, base: str, categorias: Iterable[str]) -> list[Producto]:
    vistos: dict[str, Producto] = {}
    for cat in categorias:
        after, total = 0, None
        while True:
            variables = {
                "first": 50,
                "after": str(after),
                "sort": "price_asc",
                "term": "",
                "selectedFacets": [{"key": "category-1", "value": cat}],
            }
            r = _get(
                _FS_QUERY,
                params={"operationName": "ProductsQuery", "variables": json.dumps(variables)},
            )
            if r.status_code != 200:
                nota(f"  [{tienda}] {cat}: HTTP {r.status_code}")
                break
            try:
                datos = r.json()["data"]["search"]["products"]
            except (ValueError, KeyError, TypeError):
                nota(f"  [{tienda}] {cat}: respuesta inesperada {r.text[:200]}")
                break
            total = datos["pageInfo"]["totalCount"]
            for e in datos["edges"]:
                n = e["node"]
                for o in (n.get("offers") or {}).get("offers", [])[:1]:
                    p = Producto(
                        tienda=tienda,
                        id=str(n["sku"]),
                        nombre=n["name"],
                        precio=float(o["price"]),
                        moneda="UYU",
                        url=f"{base}/{n['slug']}/p",
                        precio_lista=float(o["listPrice"]) if o.get("listPrice") else None,
                        disponible="InStock" in (o.get("availability") or ""),
                    )
                    vistos[p.clave] = p
            after += 50
            if after >= total or not datos["edges"] or after >= 3000:
                break
        nota(f"  [{tienda}] {cat}: {total} declarados")
    return list(vistos.values())


# ---------------------------------------------------------------- Devoto (Blazor; solo primera página de cada categoría)
_DEV_ITEM = re.compile(
    r'href="(?:https://www\.devoto\.com\.uy)?/?(product/[a-z0-9-]+/(\d+))"[^>]*>.*?alt="([^"]+)".*?'
    r'(U\$S|\$)\s*</span>\s*<span[^>]*>\s*([\d.,]+)',
    re.S,
)


def devoto(tienda: str, categorias: Iterable[str]) -> list[Producto]:
    vistos: dict[str, Producto] = {}
    for cat in categorias:
        r = _get(f"https://www.devoto.com.uy/products/category/{cat}")
        if r.status_code != 200:
            nota(f"  [{tienda}] {cat}: HTTP {r.status_code}")
            continue
        n = 0
        for m in _DEV_ITEM.finditer(r.text):
            ruta, pid, nombre, sim, monto = m.groups()
            p = Producto(
                tienda=tienda,
                id=pid,
                nombre=html.unescape(nombre),
                precio=numero(monto),
                moneda=moneda(sim),
                url=f"https://www.devoto.com.uy/{ruta}",
            )
            vistos.setdefault(p.clave, p)
            n += 1
        nota(f"  [{tienda}] {cat}: {n} leídos")
    return list(vistos.values())


# ---------------------------------------------------------------- Loi (feed público oficial, límite 100 pedidos/min)
# El filtro por categoría del feed no funciona, así que se trae todo y se descartan rubros ajenos.
_LOI_EXCLUIR = re.compile(
    r"perfum|fragan|maquill|belleza|cosm[eé]t|crema|cabello|piel|u[ñn]as|ropa|moda|calzado|"
    r"zapat|cartera|bolso|mochila|bijou|joya|beb[eé]|juguet|lencer|pijama|remera|buzo|campera",
    re.I,
)


def loi(tienda: str) -> list[Producto]:
    prods: list[Producto] = []
    pag, paginas, descartados = 1, 1, 0
    while pag <= paginas and pag <= 80:
        r = _get(f"https://loi.com.uy/api/v1/products.json?per_page=100&page={pag}")
        if r.status_code != 200:
            nota(f"  [{tienda}] pág {pag}: HTTP {r.status_code}")
            break
        d = r.json()
        paginas = d.get("total_pages") or 0
        for p in d.get("products", []):
            cats = " ".join(c.get("name", "") + " " + c.get("slug", "") for c in p.get("category_hierarchy") or [])
            if _LOI_EXCLUIR.search(cats):
                descartados += 1
                continue
            precio = p.get("price") or {}
            prods.append(
                Producto(
                    tienda=tienda,
                    id=str(p["id"]),
                    nombre=p["title"],
                    precio=float(precio.get("amount") or 0),
                    moneda="USD" if precio.get("currency") == "USD" else "UYU",
                    url=p["url"],
                    precio_lista=float(precio["original_amount"]) if precio.get("original_amount") else None,
                    disponible=p.get("availability") == "in_stock",
                )
            )
        pag += 1
        time.sleep(0.7)  # respeta el límite de 100 pedidos por minuto
    nota(f"  [{tienda}] {len(prods)} leídos, {descartados} de otros rubros descartados")
    return prods


# ---------------------------------------------------------------- VTEX clásico (El Dorado)
def vtex(tienda: str, base: str, maximo: int = 2500, fq: str | None = None) -> list[Producto]:
    vistos: dict[str, Producto] = {}
    desde, total = 0, None
    while desde < maximo:
        r = _get(f"{base}/api/catalog_system/pub/products/search", params={"_from": desde, "_to": desde + 49, **({"fq": fq} if fq else {})})
        if r.status_code not in (200, 206):
            nota(f"  [{tienda}] desde {desde}: HTTP {r.status_code}")
            break
        if total is None:
            m = re.search(r"/(\d+)$", r.headers.get("resources", ""))
            total = int(m.group(1)) if m else maximo
        lote = r.json()
        if not lote:
            break
        for pr in lote:
            for it in pr.get("items", [])[:20]:
                of = ((it.get("sellers") or [{}])[0]).get("commertialOffer") or {}
                if not of.get("Price"):
                    continue
                lista = of.get("ListPrice") or of.get("PriceWithoutDiscount")
                p = Producto(
                    tienda=tienda,
                    id=str(it["itemId"]),
                    nombre=it.get("nameComplete") or pr["productName"],
                    precio=float(of["Price"]),
                    moneda="UYU",
                    url=pr.get("link") or f"{base}/{pr['linkText']}/p",
                    precio_lista=float(lista) if lista and lista > of["Price"] else None,
                    disponible=(of.get("AvailableQuantity") or 0) > 0,
                )
                vistos[p.clave] = p
        desde += 50
        if desde >= total:
            break
    nota(f"  [{tienda}] {fq or 'todo'}: {total} declarados")
    return list(vistos.values())


# ---------------------------------------------------------------- Sodimac (plataforma Falabella; datos en __NEXT_DATA__)
_SOD = "https://www.sodimac.com.uy/sodimac-uy"


def sodimac(tienda: str, categorias: Iterable[str], max_paginas: int = 60) -> list[Producto]:
    vistos: dict[str, Producto] = {}
    for cat in categorias:
        total = None
        for pag in range(1, max_paginas + 1):
            sd = None
            for intento in range(2):  # a veces la página llega sin el listado; se reintenta una vez
                r = _get(f"{_SOD}/category/{cat}/x?currentpage={pag}")
                m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
                try:
                    sd = json.loads(m.group(1))["props"]["pageProps"]["searchProps"]["searchData"]
                    break
                except (AttributeError, KeyError, TypeError, ValueError):
                    time.sleep(3)
            if sd is None:
                nota(f"  [{tienda}] {cat} pág {pag}: HTTP {r.status_code} sin datos")
                break
            pg = sd.get("pagination") or {}
            total = pg.get("count", 0)
            if pg.get("currentPage") != pag:
                break
            for x in sd.get("results") or []:
                precios = {pr.get("type"): pr for pr in x.get("prices") or []}
                actual = min(
                    (pr for pr in x.get("prices") or [] if pr.get("priceWithoutFormatting")),
                    key=lambda pr: pr["priceWithoutFormatting"],
                    default=None,
                )
                if not actual:
                    continue
                normal = precios.get("NORMAL")
                lista = normal["priceWithoutFormatting"] if normal else None
                p = Producto(
                    tienda=tienda,
                    id=str(x.get("skuId") or x["productId"]),
                    nombre=" ".join(filter(None, [x.get("brand"), x.get("displayName")])),
                    precio=float(actual["priceWithoutFormatting"]),
                    moneda=moneda(actual.get("symbol") or "$"),
                    url=x.get("url") or f"{_SOD}/product/{x['productId']}/x/{x.get('skuId') or x['productId']}",
                    precio_lista=float(lista) if lista and lista > actual["priceWithoutFormatting"] else None,
                )
                vistos[p.clave] = p
            if pag * (pg.get("perPage") or 40) >= total:
                break
            time.sleep(0.5)
        nota(f"  [{tienda}] {cat}: {total} declarados")
    return list(vistos.values())


# ---------------------------------------------------------------- Magento 2 (El Emporio del Hogar; GraphQL público)
_MAG_Q = (
    "{products(search:\"\", %s pageSize:%d, currentPage:%d){total_count items{sku name url_key url_suffix stock_status "
    "price_range{minimum_price{final_price{value currency} regular_price{value}}}}}}"
)


def magento(tienda: str, base: str, categoria: str | None = None, por_pagina: int = 100, max_paginas: int = 60) -> list[Producto]:
    filtro = f'filter:{{category_id:{{eq:"{categoria}"}}}}' if categoria else ""
    vistos: dict[str, Producto] = {}
    total = None
    for pag in range(1, max_paginas + 1):
        r = _get(f"{base}/graphql", params={"query": _MAG_Q % (filtro, por_pagina, pag)})
        try:
            datos = r.json()["data"]["products"]
        except (ValueError, KeyError, TypeError):
            nota(f"  [{tienda}] pág {pag}: HTTP {r.status_code} {r.text[:150]}")
            break
        total = datos["total_count"]
        for it in datos["items"]:
            mp = it["price_range"]["minimum_price"]
            precio, lista = mp["final_price"]["value"], (mp.get("regular_price") or {}).get("value")
            if not precio:
                continue
            p = Producto(
                tienda=tienda,
                id=it["sku"],
                nombre=it["name"].strip(),
                precio=float(precio),
                moneda="USD" if mp["final_price"].get("currency") == "USD" else "UYU",
                url=f"{base}/{it['url_key']}{it.get('url_suffix') or ''}",
                precio_lista=float(lista) if lista and lista > precio else None,
                disponible=it.get("stock_status") == "IN_STOCK",
            )
            vistos[p.clave] = p
        if pag * por_pagina >= total or not datos["items"]:
            break
    nota(f"  [{tienda}] {total} declarados")
    return list(vistos.values())


# ---------------------------------------------------------------- WooCommerce (Mi Uruguay / Xiaomi; Store API pública)
def woocommerce(tienda: str, base: str, por_pagina: int = 100, max_paginas: int = 30,
                categorias: Iterable[str] | None = None) -> list[Producto]:
    """API pública de WooCommerce. `categorias`: nombres (slug) de las secciones a leer; sin ellas, todo el catálogo."""
    vistos: dict[str, Producto] = {}
    total = 0
    for cat in (list(categorias) if categorias else [None]):
        for pag in range(1, max_paginas + 1):
            params = {"per_page": por_pagina, "page": pag}
            if cat:
                params["category"] = cat
            r = _get(f"{base}/wp-json/wc/store/v1/products", params=params)
            if r.status_code != 200:
                nota(f"  [{tienda}] {cat or 'todo'} pág {pag}: HTTP {r.status_code}")
                break
            try:
                lote = r.json()
            except ValueError:
                nota(f"  [{tienda}] pág {pag}: respuesta inesperada {r.text[:150]}")
                break
            if pag == 1:
                total += int(r.headers.get("x-wp-total") or 0)
            for it in lote:
                pr = it.get("prices") or {}
                div = 10 ** int(pr.get("currency_minor_unit") or 0)
                try:
                    precio = float(pr.get("price") or 0) / div
                    lista = float(pr.get("regular_price") or 0) / div
                except ValueError:
                    continue
                if not precio:
                    continue
                p = Producto(
                    tienda=tienda,
                    id=str(it["id"]),
                    nombre=html.unescape(it["name"]).strip(),
                    precio=precio,
                    moneda="USD" if pr.get("currency_code") == "USD" else "UYU",
                    url=it["permalink"],
                    precio_lista=lista if lista > precio else None,
                    disponible=bool(it.get("is_in_stock", True)),
                )
                vistos[p.clave] = p
            paginas = int(r.headers.get("x-wp-totalpages") or 1)
            if pag >= paginas or not lote:
                break
    nota(f"  [{tienda}] {total} declarados")
    return list(vistos.values())


# ---------------------------------------------------------------- Retai.la (Net PC)
def retaila(tienda: str, base: str, por_pagina: int = 100, max_paginas: int = 30) -> list[Producto]:
    """Tiendas hechas con Retai.la: API JSON en /api/products?l=N&p=N."""
    vistos: dict[str, Producto] = {}
    total = None
    for pag in range(1, max_paginas + 1):
        r = _get(f"{base}/api/products", params={"l": por_pagina, "p": pag, "sort": "newest"})
        if r.status_code != 200:
            nota(f"  [{tienda}] pág {pag}: HTTP {r.status_code}")
            break
        try:
            datos = r.json()
        except ValueError:
            nota(f"  [{tienda}] pág {pag}: respuesta inesperada {r.text[:150]}")
            break
        lote = datos.get("items") or []
        total = datos.get("total", total)
        for it in lote:
            if it.get("status") not in (None, "ACTIVE"):
                continue
            for v in it.get("variants") or []:
                if v.get("status") not in (None, "ACTIVE"):
                    continue
                try:
                    precio = float(v.get("price") or 0)
                    lista = float(v.get("compareAtPrice") or 0)
                except ValueError:
                    continue
                if not precio:
                    continue
                p = Producto(
                    tienda=tienda,
                    id=str(v.get("sku") or v.get("id")),
                    nombre=html.unescape(it["name"]).strip(),
                    precio=precio,
                    moneda="USD" if v.get("currency") == "USD" else "UYU",
                    url=f"{base}/producto/{it['slug']}",
                    precio_lista=lista if lista > precio else None,
                    disponible=(v.get("stock") or 0) > 0,
                )
                vistos[p.clave] = p
        if len(lote) < por_pagina:
            break
    nota(f"  [{tienda}] {total} declarados")
    return list(vistos.values())


# ---------------------------------------------------------------- Configuración
TIENDAS: dict[str, Callable[[], list[Producto]]] = {
    "Loi": lambda: loi("Loi"),
    "ZonaTecno": lambda: fenicio(
        "ZonaTecno",
        "https://www.zonatecno.com.uy",
        [
            "audio-foto-y-video",
            "celulares-relojes-y-tablets",
            "consolas-y-accesorios",
            "informatica",
            "notebooks-y-pc",
            "movilidad-electrica",
            "zona-home",
        ],
    ),
    "AMV Store": lambda: fenicio(
        "AMV Store",
        "https://amvstore.com.uy",
        [
            "celulares-y-tecnologia",
            "electrodomesticos",
            "informatica",
            "notebooks-y-accesorios",
            "tv-audio-y-video",
        ],
    ),
    "Soy Santander": lambda: fenicio(
        "Soy Santander",
        "https://tienda.soysantander.com.uy",
        [
            "electrodomesticos",
            "gaming",
            "informatica",
            "tecnologia",
            "televisores-audio-y-video",
        ],
    ),
    "Cover Company": lambda: shopify("Cover Company", "https://www.covercompany.com.uy"),
    "Multiahorro / Tata": lambda: faststore(
        "Multiahorro / Tata",
        "https://www.tata.com.uy",
        [
            "electrodomesticos-y-aires-ac-",
            "pequenos-electrodomesticos",
            "climatizacion",
            "smart-tv-y-audio",
            "electronica-audio-y-video",
            "tecnologia",
            "computacion",
            "celulares-y-telefonia",
            "consolas-y-videojuegos",
        ],
    ),
    "Devoto": lambda: devoto(
        "Devoto",
        ["tv-y-audio/20", "celulares-y-telefonia/21", "electrodomesticos/22", "tecnologia/23"],
    ),
    "El Dorado": lambda: vtex("El Dorado", "https://www.eldorado.com.uy", fq="C:/4/"),  # Electro, audio y TV
    "Oportuna": lambda: fenicio(
        "Oportuna",
        "https://www.oportuna.com.uy",
        ["audio-y-tv", "celulares", "electrodomesticos", "tecnologia-y-computacion", "outlet"],
    ),
    "UruMarket": lambda: fenicio(
        "UruMarket",
        "https://www.urumarket.com.uy",
        ["celulares", "notebooks", "tablets", "accesorios", "oportunidades"],
    ),
    "La Tentación": lambda: fenicio(
        "La Tentación",
        "https://www.latentacion.com.uy",
        ["celulares-y-telefonia", "computacion", "consolas", "electrodomesticos", "electronica-audio-y-video"],
    ),
    "Divino": lambda: fenicio("Divino", "https://www.divino.com.uy", ["electrodomesticos"]),
    "Sodimac": lambda: sodimac(
        "Sodimac",
        [
            "cat1140017",  # Electrohogar y climatización
            "cat1140019",  # Electrodomésticos del hogar
            "cat1140011",  # Electrodomésticos de cocina
        ],
    ),
    "Tecsys": lambda: woocommerce("Tecsys", "https://tecsys.com.uy", max_paginas=60),  # ~5.000 productos, en USD
    "Market UY": lambda: fenicio(
        "Market UY",
        "https://www.market.com.uy",
        ["celulares", "informatica", "gaming", "hogar", "wearables", "audio", "accesorios"],
    ),
    "Mi Uruguay (Xiaomi)": lambda: woocommerce("Mi Uruguay (Xiaomi)", "https://miuruguay.com.uy"),
    "El Emporio del Hogar": lambda: magento(
        "El Emporio del Hogar", "https://www.elemporiodelhogar.com.uy", categoria="272"  # Electrodomésticos
    ),
    "LG Uruguay": lambda: fenicio("LG Uruguay", "https://www.ltienda.com.uy", ["catalogo"]),  # ~110 productos
    "Samsung (Stienda)": lambda: fenicio("Samsung (Stienda)", "https://stienda.uy", ["catalogo"]),  # ~250 productos
    "MundoMac": lambda: fenicio("MundoMac", "https://www.mundomac.com", ["catalogo"]),  # ~320 productos, Apple
    "Universo Binario": lambda: fenicio("Universo Binario", "https://universobinario.com", ["catalogo"], max_paginas=350),  # ~4.000 productos
    "Whirlpool": lambda: fenicio("Whirlpool", "https://www.whirlpool.com.uy", ["catalogo"]),  # ~44 productos
    "Net PC": lambda: retaila("Net PC", "https://netpc.uy"),  # en USD
    "GameStop UY": lambda: fenicio("GameStop UY", "https://www.gamestop.com.uy", ["catalogo"]),  # ~830 productos
    "Zonalaptop": lambda: fenicio("Zonalaptop", "https://zonalaptop.com.uy", ["catalogo"]),  # ~126 productos
    "Nstore": lambda: fenicio("Nstore", "https://nstore.com.uy", ["catalogo"]),  # ~800 productos
    "Barraca Europa": lambda: fenicio("Barraca Europa", "https://www.barracaeuropa.com.uy", ["catalogo"]),  # ~550 productos
    "Tienda Cabal": lambda: fenicio("Tienda Cabal", "https://tiendacabal.com.uy", ["catalogo"]),  # ~370 productos
    "Compupel": lambda: fenicio("Compupel", "https://www.compupel.com.uy", ["catalogo"]),  # ~460 productos
    "X Uruguay": lambda: fenicio("X Uruguay", "https://www.xuruguay.com.uy", ["catalogo"], max_paginas=320),  # ~3.500 productos
    "Dimm": lambda: fenicio(
        "Dimm",
        "https://www.dimm.com.uy",
        ["electrodomesticos", "imagen-sonido", "celulares", "informatica", "consolas", "outlet"],
    ),
    "Uruimporta": lambda: woocommerce(
        "Uruimporta",
        "https://www.uruimporta.com.uy",
        categorias=["electrodomestico", "electricidad-iluminacion", "herramientas"],
    ),
    # Electroventas: solo tecnología, electrodomésticos y entretenimiento (lo de hogar va al otro cazador)
    "Electroventas": lambda: fenicio(
        "Electroventas",
        "https://www.electroventas.com.uy",
        [
            "celulares", "accesorios-celulares", "gaming", "informatica", "imagen-audio", "smartwatch",
            "electrodomesticos-cocina", "electrodomesticos-refrigeracion", "electrodomesticos-limpieza",
            "electrodomesticos-climatizacion", "electrodomesticos-hogar",
            "instrumentos-musicales", "fiesta", "ocio",  # entretenimiento
        ],
    ),
}
