import json
import re
import unicodedata
import urllib.request
from shapely.geometry import Point, shape
from shapely.strtree import STRtree

URL_GEOBOUNDARIES_ADM0 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM0.geojson"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"
ARQUIVO_SAIDA = "capitais.geojson"


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    return re.sub(r"[^a-z0-9]", "", texto.lower()).replace("k", "c").replace("y", "i")


def limpar_nome_capital(texto):
    if not texto:
        return ""
    limpo = re.sub(r"\s*\([^)]*\)", "", texto).strip()
    limpo = re.sub(
        r"^(Cidade\s+de|City\s+of|Municipality\s+of|Município\s+de|Comuna\s+de)\s+",
        "",
        limpo,
        flags=re.IGNORECASE,
    ).strip()
    return limpo or texto


def carregar_mascara_costeira_adm0():
    print("Baixando contorno costeiro global para validação de capitais...", flush=True)
    req = urllib.request.Request(
        URL_GEOBOUNDARIES_ADM0,
        headers={"User-Agent": "AtlasMundialSeculoXXI/12.2"},
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados = json.loads(resp.read().decode("utf-8"))

    geometrias = []
    metadados = []

    for feat in dados.get("features", []):
        geom_raw = feat.get("geometry")
        if not geom_raw:
            continue
        try:
            geom = shape(geom_raw)
            if not geom.is_valid:
                geom = geom.buffer(0)
            if geom.is_empty:
                continue

            if geom.geom_type == "MultiPolygon":
                maior_poly = max(geom.geoms, key=lambda g: g.area)
                ponto_interno = maior_poly.representative_point()
            else:
                ponto_interno = geom.representative_point()

            geometrias.append(geom)
            metadados.append({
                "lat_interna": round(float(ponto_interno.y), 4),
                "lng_interna": round(float(ponto_interno.x), 4),
            })
        except Exception:
            continue

    arvore = STRtree(geometrias)
    return geometrias, metadados, arvore


def garantir_terra_firme_costeira(lat, lng, geometrias, metadados, arvore):
    pt = Point(lng, lat)
    for idx in arvore.query(pt):
        if geometrias[idx].contains(pt):
            return round(float(lat), 4), round(float(lng), 4)

    buffer_pt = pt.buffer(0.25)
    melhor_idx = None
    menor_dist = 999.0
    for idx in arvore.query(buffer_pt):
        d = geometrias[idx].distance(pt)
        if d < menor_dist:
            menor_dist = d
            melhor_idx = int(idx)

    if melhor_idx is not None:
        geom = geometrias[melhor_idx]
        for raio in (0.02, 0.05, 0.1, 0.2):
            for dx, dy in [(raio, 0), (-raio, 0), (0, raio), (0, -raio), (raio, raio), (-raio, -raio)]:
                cand = Point(lng + dx, lat + dy)
                if geom.contains(cand):
                    return round(float(cand.y), 4), round(float(cand.x), 4)
        return metadados[melhor_idx]["lat_interna"], metadados[melhor_idx]["lng_interna"]

    return round(float(lat), 4), round(float(lng), 4)


def gerar_capitais_geojson():
    print(f"Lendo cascata validada de {ARQUIVO_CACHE_CASCATA}...", flush=True)
    with open(ARQUIVO_CACHE_CASCATA, "r", encoding="utf-8") as f:
        cascata = json.load(f)

    paises_validos = set(cascata.get("paises_validos", []))
    capitais_nacionais_wd = cascata.get("capitais_nacionais_wd", [])
    capitais_nacionais_gn = cascata.get("capitais_nacionais_gn", [])
    capitais_regionais = cascata.get("capitais_regionais", [])

    geometrias_costa, metadados_costa, arvore_costa = carregar_mascara_costeira_adm0()

    features = []
    vistas_nacionais = set()
    vistas_regionais = set()

    # 1. Capitais Nacionais (Nível 0 / capital = 1) - Wikidata + fallback GeoNames (PPLC)
    for idx, cap in enumerate(capitais_nacionais_wd):
        iso = (cap.get("iso") or "").upper()
        if paises_validos and iso not in paises_validos:
            continue
        nome_limpo = limpar_nome_capital(cap.get("nome", ""))
        chave = (iso, normalizar_nome(nome_limpo))
        if not nome_limpo or chave in vistas_nacionais:
            continue

        lat_t, lng_t = garantir_terra_firme_costeira(
            float(cap["lat"]), float(cap["lng"]), geometrias_costa, metadados_costa, arvore_costa
        )
        vistas_nacionais.add(chave)
        features.append({
            "type": "Feature",
            "properties": {
                "id": f"c0_wd_{iso}_{idx}",
                "nome": nome_limpo,
                "pais": iso,
                "nivel": 0,
                "capital": 1,
            },
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        })

    # Complemento de capitais nacionais via GeoNames (PPLC) caso algum país tenha ficado sem no Wikidata
    isos_com_cap_nacional = {k[0] for k in vistas_nacionais}
    for cap_gn in sorted(capitais_nacionais_gn, key=lambda x: -int(x.get("pop", 0))):
        iso = (cap_gn.get("pais") or "").upper()
        if iso in isos_com_cap_nacional:
            continue
        if paises_validos and iso not in paises_validos:
            continue
        nome_limpo = limpar_nome_capital(cap_gn.get("nome", ""))
        chave = (iso, normalizar_nome(nome_limpo))
        if not nome_limpo or chave in vistas_nacionais:
            continue

        lat_t, lng_t = garantir_terra_firme_costeira(
            float(cap_gn["lat"]), float(cap_gn["lng"]), geometrias_costa, metadados_costa, arvore_costa
        )
        vistas_nacionais.add(chave)
        isos_com_cap_nacional.add(iso)
        features.append({
            "type": "Feature",
            "properties": {
                "id": f"c0_gn_{cap_gn.get('id', iso)}",
                "nome": nome_limpo,
                "pais": iso,
                "nivel": 0,
                "capital": 1,
            },
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        })

    # 2. Capitais Regionais em Cascata (Nível 1 -> Nível 2 -> Nível 3) já validadas dentro dos polígonos reais
    for cap in sorted(capitais_regionais, key=lambda x: (int(x.get("nivel", 1)), x.get("pais", ""), x.get("nome", ""))):
        iso = (cap.get("pais") or "").upper()
        nivel = int(cap.get("nivel", 1))
        nome_limpo = limpar_nome_capital(cap.get("nome", ""))
        chave = (iso, nivel, normalizar_nome(nome_limpo), round(float(cap["lat"]), 2), round(float(cap["lng"]), 2))
        if not nome_limpo or chave in vistas_regionais:
            continue

        lat_t, lng_t = garantir_terra_firme_costeira(
            float(cap["lat"]), float(cap["lng"]), geometrias_costa, metadados_costa, arvore_costa
        )
        vistas_regionais.add(chave)
        features.append({
            "type": "Feature",
            "properties": {
                "id": cap.get("id", f"c{nivel}_{iso}"),
                "nome": nome_limpo,
                "pais": iso,
                "nivel": nivel,
                "capital": int(cap.get("capital", nivel + 1)),
            },
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        })

    features.sort(key=lambda f: (f["properties"]["nivel"], f["properties"]["pais"], f["properties"]["nome"]))
    geojson = {"type": "FeatureCollection", "features": features}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    qtd_n0 = sum(1 for f in features if f["properties"]["nivel"] == 0)
    qtd_n1 = sum(1 for f in features if f["properties"]["nivel"] == 1)
    qtd_n2 = sum(1 for f in features if f["properties"]["nivel"] == 2)
    qtd_n3 = sum(1 for f in features if f["properties"]["nivel"] == 3)
    print(
        f"Concluído v12.2: {len(features)} capitais salvas em {ARQUIVO_SAIDA} "
        f"(N0={qtd_n0}, N1={qtd_n1}, N2={qtd_n2}, N3={qtd_n3}).",
        flush=True,
    )


if __name__ == "__main__":
    gerar_capitais_geojson()