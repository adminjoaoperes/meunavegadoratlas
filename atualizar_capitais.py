import io
import json
import math
import os
import re
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"
ARQUIVO_SAIDA = "capitais.geojson"


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    return re.sub(r"[^a-z0-9]", "", texto.lower()).replace("k", "c").replace("y", "i")


def distancia_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def baixar_capitais_nacionais_wikidata():
    capitais_wd = []
    query = """
    SELECT DISTINCT ?iso ?capLabel ?capWikiPt ?capCoord WHERE {
      ?country wdt:P297 ?iso .
      ?country wdt:P36 ?cap .
      ?cap wdt:P625 ?capCoord .
      FILTER NOT EXISTS { ?country wdt:P31 wd:Q3024240 }
      OPTIONAL {
        ?sitelink schema:about ?cap ;
                  schema:isPartOf <https://pt.wikipedia.org/> ;
                  schema:name ?capWikiPt .
      }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }
    }
    """
    url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/10.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
            "Accept": "application/sparql-results+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        for b in dados.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper()
            cap_lbl = b.get("capLabel", {}).get("value", "")
            cap_wiki_pt = b.get("capWikiPt", {}).get("value", "")
            if cap_wiki_pt:
                cap_wiki_pt = re.sub(r"\s*\([^)]*\)", "", cap_wiki_pt).strip()
            cap_coord = b.get("capCoord", {}).get("value", "")
            m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
            melhor_nome = cap_wiki_pt or (cap_lbl if (cap_lbl and not cap_lbl.startswith("Q")) else "")
            if iso and melhor_nome and m:
                capitais_wd.append({
                    "iso": iso,
                    "nome": melhor_nome,
                    "lng": round(float(m.group(1)), 4),
                    "lat": round(float(m.group(2)), 4),
                })
    except Exception as e:
        print(f"Aviso capitais nacionais Wikidata: {e}")
    return capitais_wd


def gerar_geojson():
    capitais_wd_nacionais = baixar_capitais_nacionais_wikidata()

    paises_validos = set()
    capitais_regionais_cascata = []

    if os.path.exists(ARQUIVO_CACHE_CASCATA):
        with open(ARQUIVO_CACHE_CASCATA, "r", encoding="utf-8") as f_cache:
            pacote = json.load(f_cache)
            paises_validos = set(pacote.get("paises_validos", []))
            capitais_regionais_cascata = pacote.get("capitais_regionais", [])

    print("Baixando GeoNames para complemento de capitais nacionais (PPLC)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/10.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    sedes_nacionais_gn = []
    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        with zf.open("allCountries.txt") as f:
            for linha_bytes in f:
                colunas = linha_bytes.decode("utf-8").rstrip("\r\n").split("\t")
                if len(colunas) < 15:
                    continue
                if colunas[6] == "P" and colunas[7] == "PPLC" and colunas[8]:
                    sedes_nacionais_gn.append({
                        "id": colunas[0],
                        "nome": colunas[1],
                        "pais": colunas[8],
                        "lat": round(float(colunas[4]), 4),
                        "lng": round(float(colunas[5]), 4),
                    })

    features = []
    vistas_por_pais_e_nome = defaultdict(set)
    coords_nacionais_por_pais = defaultdict(list)

    # 1. Capitais Nacionais (Nível 0 — Wikidata/Wikipédia PT + complemento GeoNames PPLC)
    wd_por_pais = defaultdict(list)
    for cap_w in capitais_wd_nacionais:
        wd_por_pais[cap_w["iso"]].append(cap_w)

    todos_paises = sorted(paises_validos | set(wd_por_pais.keys()) | {x["pais"] for x in sedes_nacionais_gn})
    for pais_iso in todos_paises:
        if wd_por_pais[pais_iso]:
            for idx_w, cap_w in enumerate(wd_por_pais[pais_iso]):
                nm = normalizar_nome(cap_w["nome"])
                if not nm or nm in vistas_por_pais_e_nome[pais_iso]:
                    continue
                vistas_por_pais_e_nome[pais_iso].add(nm)
                coords_nacionais_por_pais[pais_iso].append((cap_w["lat"], cap_w["lng"]))
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"wd_cap0_{pais_iso}_{idx_w}",
                        "nome": cap_w["nome"],
                        "pais": pais_iso,
                        "nivel": 0,
                        "capital": 1,
                    },
                    "geometry": {"type": "Point", "coordinates": [cap_w["lng"], cap_w["lat"]]},
                })
        else:
            for s_gn in sedes_nacionais_gn:
                if s_gn["pais"] != pais_iso:
                    continue
                nm = normalizar_nome(s_gn["nome"])
                if not nm or nm in vistas_por_pais_e_nome[pais_iso]:
                    continue
                vistas_por_pais_e_nome[pais_iso].add(nm)
                coords_nacionais_por_pais[pais_iso].append((s_gn["lat"], s_gn["lng"]))
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": s_gn["id"],
                        "nome": s_gn["nome"],
                        "pais": pais_iso,
                        "nivel": 0,
                        "capital": 1,
                    },
                    "geometry": {"type": "Point", "coordinates": [s_gn["lng"], s_gn["lat"]]},
                })

    # 2. Capitais Regionais (Níveis 1, 2 e 3) geradas pela cascata de fronteiras OpenMapTiles/OSM
    # Sem bloqueios de população nem distância mínima — apenas deduplicação exata de nome/ponto
    capitais_regionais_cascata.sort(key=lambda c: (c["nivel"], str(c["id"])))
    for cap in capitais_regionais_cascata:
        pais_iso = cap["pais"]
        nm = normalizar_nome(cap["nome"])
        if not nm:
            continue

        # Evita apenas repetir exatamente a mesma cidade já marcada como capital de nível superior no mesmo país
        if nm in vistas_por_pais_e_nome[pais_iso]:
            continue

        vistas_por_pais_e_nome[pais_iso].add(nm)
        features.append({
            "type": "Feature",
            "properties": {
                "id": cap["id"],
                "nome": cap["nome"],
                "pais": pais_iso,
                "nivel": cap["nivel"],
                "capital": cap["capital"],
            },
            "geometry": {"type": "Point", "coordinates": [cap["lng"], cap["lat"]]},
        })

    features.sort(key=lambda x: x["properties"]["nivel"])
    geojson = {"type": "FeatureCollection", "features": features}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído v10.0: {len(features)} capitais salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()
