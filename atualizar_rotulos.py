import json
import math
import re
import socket
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import defaultdict

socket.setdefaulttimeout(45)

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.openstreetmap.ru/api/interpreter",
]

ARQUIVO_SAIDA = "rotulos_admin.geojson"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"

PALAVRAS_INVALIDAS_CAPITAL = {
    "o", "a", "os", "as", "um", "uma", "uns", "umas",
    "seu", "sua", "seus", "suas", "este", "esta", "esse", "essa",
    "the", "an", "its", "his", "her", "this", "that",
}

TIPOS_PURAMENTE_LOCAIS = {
    "municipality", "commune", "city", "town", "village", "suburb",
    "borough", "hamlet", "locality", "quarter", "neighbourhood",
    "parish", "ward", "barrio", "gemeinde", "comune", "concelho",
    "freguesia", "municipio", "município",
}

TIPOS_REGIONAIS_REAIS = {
    "state", "province", "region", "department", "departement",
    "district", "county", "prefecture", "oblast", "wilaya",
    "governorate", "arrondissement", "canton", "territory",
    "autonomous_region", "federal_district",
}


def reparar_mojibake_utf8(texto):
    if not texto:
        return ""
    s = str(texto)
    if "Ã" in s or "Â" in s or "â" in s:
        for enc in ("latin-1", "cp1252"):
            try:
                tentativa = s.encode(enc).decode("utf-8")
                if tentativa and "Ã" not in tentativa:
                    s = tentativa
                    break
            except Exception:
                pass
    return re.sub(r"\s+", " ", s.replace("\ufffd", "")).strip()


def normalizar_nome(texto):
    texto = reparar_mojibake_utf8(texto)
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    texto = re.sub(
        r"^(Wilaya|Provincia|Província|Province|Estado|Região|Región|Region|Région|Prefecture|Oblast|Distrito|Departement|Departamento|Department|Cercle|Governorate|Gouvernorat|Comuna|Commune|Municipio|Município|Municipality|County|Condado|Arrondissement|Krai|Okrug|Raion)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    texto = re.sub(
        r"\s+(Province|Província|Provincia|State|Estado|Region|Região|Région|Prefecture|Oblast|District|Distrito|Department|Departamento|Departement|Governorate|County|Condado|Commune|Comuna|Arrondissement|Krai|Okrug|Raion|ili|Buyuksehir Belediyesi)$",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[^a-z0-9]", "", texto.lower()).replace("k", "c").replace("y", "i")


def limpar_prefixo_exibicao(texto):
    texto = reparar_mojibake_utf8(texto)
    if not texto:
        return ""
    limpo = re.sub(
        r"^(Região|Región|Region|Région|Wilaya|Provincia|Província|Province|Estado|Département|Departamento|Department|Governorate|Gouvernorat|Arrondissement)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    ).strip()
    limpo = re.sub(
        r"\s+(Province|Província|Provincia|State|Estado|Region|Região|Région|Department|Departamento|Département|Governorate|County|District|Distrito|Prefecture|Oblast|Arrondissement)$",
        "",
        limpo,
        flags=re.IGNORECASE,
    ).strip()
    limpo = re.sub(r"\s+y\s+", " e ", limpo, flags=re.IGNORECASE)
    return limpo or texto


def transliterar_para_portugues(texto):
    texto = reparar_mojibake_utf8(texto)
    if not texto:
        return ""
    t = limpar_prefixo_exibicao(texto)
    substituicoes = [
        (r"\bNorth\b", "Norte"),
        (r"\bSouth\b", "Sul"),
        (r"\bEast\b", "Leste"),
        (r"\bWest\b", "Oeste"),
        (r"\bNortheast\b", "Nordeste"),
        (r"\bNorthwest\b", "Noroeste"),
        (r"\bSoutheast\b", "Sudeste"),
        (r"\bSouthwest\b", "Sudoeste"),
        (r"\bCentral\b", "Central"),
        (r"\bNorthern\b", "Setentrional"),
        (r"\bSouthern\b", "Meridional"),
        (r"\bEastern\b", "Oriental"),
        (r"\bWestern\b", "Ocidental"),
        (r"\bUpper\b", "Alto"),
        (r"\bLower\b", "Baixo"),
        (r"\bGreater\b", "Grande"),
        (r"\bNew\b", "Nova"),
        (r"\bOld\b", "Velha"),
        (r"\bSaint\b", "São"),
        (r"\bSt\.\b", "São"),
        (r"\bMount\b", "Monte"),
        (r"\bCape\b", "Cabo"),
        (r"\bBay\b", "Baía"),
        (r"\bGulf\b", "Golfo"),
        (r"\bPort\b", "Porto"),
        (r"\bIsland\b", "Ilha"),
        (r"\bIslands\b", "Ilhas"),
        (r"\bCoast\b", "Costa"),
        (r"\bValley\b", "Vale"),
        (r"\bMountain\b", "Montanha"),
        (r"\bMountains\b", "Montanhas"),
        (r"\bLake\b", "Lago"),
        (r"\bRiver\b", "Rio"),
        (r"\bCity\b", "Cidade"),
        (r"\bAnd\b", "e"),
        (r"\bOf\b", "de"),
        (r"\bThe\b", ""),
    ]
    for padrao, sub in substituicoes:
        t = re.sub(padrao, sub, t, flags=re.IGNORECASE)

    if any(ord(ch) > 591 for ch in t):
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode("ascii")

    t = re.sub(r"([aeiou])sh\b", r"\1xe", t, flags=re.IGNORECASE)
    t = re.sub(r"\bSh", "Ch", t)
    t = re.sub(r"\bsh", "ch", t)
    t = re.sub(r"kh", "c", t, flags=re.IGNORECASE)
    t = re.sub(r"\s{2,}", " ", t)
    return limpar_prefixo_exibicao(t.strip() or texto)


def escolher_nome_pt_osm(tags):
    for chave_pt in ("name:pt", "name:pt-BR", "official_name:pt", "short_name:pt"):
        val = reparar_mojibake_utf8(tags.get(chave_pt, ""))
        if val:
            limpo = limpar_prefixo_exibicao(val)
            if limpo:
                return limpo
    for chave_bruta in ("name", "int_name", "name:en", "name:es", "name:fr", "official_name"):
        val = reparar_mojibake_utf8(tags.get(chave_bruta, ""))
        if val:
            trad = transliterar_para_portugues(val)
            if trad:
                return trad
    return ""


def _capital_valida(nome_cap):
    limpo = limpar_prefixo_exibicao(nome_cap)
    if not limpo or len(limpo) < 2:
        return ""
    if limpo.lower() in PALAVRAS_INVALIDAS_CAPITAL:
        return ""
    return limpo


def eh_regiao_administrativa_real(tags, admin_level):
    """Determina pelas tags do OpenMapTiles/OSM se a entidade é divisão regional real ou unidade puramente local/municipal."""
    if admin_level == 2:
        return True

    place = (tags.get("place") or "").lower().strip()
    border_type = (tags.get("border_type") or "").lower().strip()
    designation = (tags.get("designation") or "").lower().strip()
    admin_type = (
        tags.get("admin_type:PT")
        or tags.get("admin_type:ES")
        or tags.get("admin_type:FR")
        or tags.get("admin_type:EN")
        or tags.get("name:prefix")
        or ""
    ).lower().strip()

    sinais_texto = " ".join([place, border_type, designation, admin_type])

    if any(t in sinais_texto for t in TIPOS_REGIONAIS_REAIS):
        return True

    if place in TIPOS_PURAMENTE_LOCAIS:
        return False

    if any(t in sinais_texto for t in TIPOS_PURAMENTE_LOCAIS):
        return False

    # Nos padrões do OpenMapTiles/OSM, admin_level 3, 4, 5 e 6 representam divisões subnacionais regionais
    # quando não estão explicitamente marcadas como município/comuna/cidade local.
    return admin_level in (3, 4, 5, 6)


def consultar_overpass_com_retry(query, idx_inicio=0, timeout=35):
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
    total_ep = len(OVERPASS_ENDPOINTS)
    for tentativa in range(total_ep * 2):
        endpoint = OVERPASS_ENDPOINTS[(idx_inicio + tentativa) % total_ep]
        try:
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={"User-Agent": "AtlasMundialSeculoXXI/24.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                texto = resp.read().decode("utf-8").strip()
                if not texto.startswith("{"):
                    raise ValueError("Resposta não-JSON do Overpass")
                return json.loads(texto)
        except Exception as e:
            print(f"Retentativa Overpass ({endpoint.split('/')[2]}): {e}", flush=True)
            time.sleep(1.5 * ((tentativa % total_ep) + 1))
    return None


def coletar_dados_unicos_osm():
    print("Consultando fonte única OpenStreetMap/OpenMapTiles (fronteiras, regiões e sedes)...", flush=True)
    rels_por_id = {}
    nos_sede = {}
    cidades_fallback = []

    blocos_geograficos = [
        ("Américas Norte/Central", "5,-180,85,-30"),
        ("América do Sul", "-60,-95,15,-30"),
        ("Europa Ocidental/Central", "34,-30,75,25"),
        ("Europa Oriental/Norte Ásia", "34,25,82,180"),
        ("África Norte/Oeste", "0,-26,38,35"),
        ("África Central/Sul/Leste", "-40,5,15,55"),
        ("Ásia Oeste/Sul", "-12,25,45,105"),
        ("Ásia Leste/Oceania", "-55,95,55,180"),
    ]

    # 1. Países e territórios (admin_level=2) e capitais nacionais
    query_n0 = """
    [out:json][timeout:45];
    relation["boundary"="administrative"]["admin_level"="2"]->.paises;
    .paises out tags center body;
    (
      node(r.paises:"admin_centre");
      node(r.paises:"capital");
    );
    out tags center;
    """
    dados_n0 = consultar_overpass_com_retry(query_n0, idx_inicio=0, timeout=50)
    if dados_n0:
        for el in dados_n0.get("elements", []):
            if el.get("type") == "relation":
                rels_por_id[el["id"]] = el
            elif el.get("type") == "node" and "lat" in el:
                nos_sede[el["id"]] = el
        print(f"OSM Nível 0 (Países/Territórios): {len(rels_por_id)} relações carregadas.", flush=True)

    # 2. Regiões administrativas subnacionais (admin_level 3..6), sedes e cidades de apoio
    for idx_b, (nome_bloco, bbox) in enumerate(blocos_geograficos):
        query_sub = f"""
        [out:json][timeout:30];
        relation["boundary"="administrative"]["admin_level"~"^(3|4|5|6)$"]({bbox})->.rels;
        .rels out tags center body;
        (
          node(r.rels:"admin_centre");
          node(r.rels:"capital");
        );
        out tags center;
        node["place"~"^(city|town)$"]({bbox});
        out tags center;
        """
        dados_b = consultar_overpass_com_retry(query_sub, idx_inicio=idx_b, timeout=38)
        if not dados_b:
            print(f"Aviso: bloco [{nome_bloco}] não respondeu após retentativas.", flush=True)
            continue

        qtd_r = 0
        for el in dados_b.get("elements", []):
            etype = el.get("type")
            if etype == "relation":
                rels_por_id[el["id"]] = el
                qtd_r += 1
            elif etype == "node" and "lat" in el:
                nos_sede[el["id"]] = el
                nt = el.get("tags", {})
                if nt.get("place") in ("city", "town"):
                    nome_c = _capital_valida(escolher_nome_pt_osm(nt))
                    if nome_c:
                        pop_raw = re.sub(r"[^\d]", "", str(nt.get("population") or "0"))
                        cidades_fallback.append({
                            "nome": nome_c,
                            "lat": round(float(el["lat"]), 4),
                            "lng": round(float(el["lon"]), 4),
                            "pop": int(pop_raw or 0),
                            "capital_tag": str(nt.get("capital") or ""),
                        })
        print(f"OSM [{nome_bloco}]: {qtd_r} relações subnacionais processadas.", flush=True)
        time.sleep(0.4)

    print(
        f"Consolidação OSM concluída: {len(rels_por_id)} relações únicas | "
        f"{len(nos_sede)} nós de sede | {len(cidades_fallback)} cidades de apoio.",
        flush=True,
    )
    return list(rels_por_id.values()), nos_sede, cidades_fallback


def distancia_graus(lat1, lng1, lat2, lng2):
    return math.hypot(lat1 - lat2, lng1 - lng2)


def buscar_cidade_proxima(lat, lng, cidades_fallback, raio_max=1.8):
    melhor = None
    melhor_score = None
    for c in cidades_fallback:
        d = distancia_graus(lat, lng, c["lat"], c["lng"])
        if d <= raio_max:
            prio_cap = 0 if c["capital_tag"] in ("yes", "2", "4", "5", "6") else 1
            score = (prio_cap, -c["pop"], d)
            if melhor_score is None or score < melhor_score:
                melhor_score = score
                melhor = c
    return melhor


def gerar_geojson():
    t0 = time.time()
    rels_osm, nos_sede, cidades_fallback = coletar_dados_unicos_osm()

    paises_n0 = {}
    regioes_por_pais = defaultdict(list)

    # Primeiro passo: identifica países/territórios (admin_level=2)
    for el in rels_osm:
        tags = el.get("tags", {})
        try:
            adm_lvl = int(tags.get("admin_level", "0"))
        except ValueError:
            continue
        if adm_lvl != 2:
            continue

        iso2 = (
            tags.get("ISO3166-1:alpha2")
            or tags.get("ISO3166-1")
            or tags.get("country_code")
            or ""
        ).upper().strip()
        if not re.match(r"^[A-Z]{2}$", iso2):
            continue

        nome_pt = escolher_nome_pt_osm(tags)
        if not nome_pt:
            continue

        center = el.get("center", {})
        lat_c = round(float(center.get("lat", 0.0)), 4)
        lng_c = round(float(center.get("lon", 0.0)), 4)
        if lat_c == 0.0 and lng_c == 0.0:
            continue

        caps_n0 = []
        for m in el.get("members", []):
            if m.get("type") == "node" and m.get("role") in ("admin_centre", "capital"):
                no = nos_sede.get(m.get("ref"))
                if no:
                    cn = _capital_valida(escolher_nome_pt_osm(no.get("tags", {})))
                    if cn:
                        caps_n0.append({
                            "nome": cn,
                            "lat": round(float(no["lat"]), 4),
                            "lng": round(float(no["lon"]), 4),
                        })

        atual = paises_n0.get(iso2)
        if atual is None or (not atual["capitais"] and caps_n0):
            paises_n0[iso2] = {
                "osm_id": el["id"],
                "iso": iso2,
                "nome_pt": nome_pt,
                "lat": lat_c,
                "lng": lng_c,
                "capitais": caps_n0,
            }

    paises_coords = [(iso, info["lat"], info["lng"]) for iso, info in paises_n0.items()]

    def inferir_iso2_por_proximidade(lat, lng):
        if not paises_coords:
            return ""
        melhor_iso = ""
        menor_d = 9999.0
        for iso_p, plat, plng in paises_coords:
            d = distancia_graus(lat, lng, plat, plng)
            if d < menor_d:
                menor_d = d
                melhor_iso = iso_p
        return melhor_iso if menor_d <= 25.0 else ""

    # Segundo passo: coleta todas as regiões administrativas reais (admin_level 3..6)
    for el in rels_osm:
        tags = el.get("tags", {})
        try:
            adm_lvl = int(tags.get("admin_level", "0"))
        except ValueError:
            continue
        if adm_lvl not in (3, 4, 5, 6):
            continue

        if not eh_regiao_administrativa_real(tags, adm_lvl):
            continue

        nome_pt = escolher_nome_pt_osm(tags)
        if not nome_pt:
            continue

        center = el.get("center", {})
        lat_c = round(float(center.get("lat", 0.0)), 4)
        lng_c = round(float(center.get("lon", 0.0)), 4)
        if lat_c == 0.0 and lng_c == 0.0:
            continue

        iso3166_2 = (tags.get("ISO3166-2") or "").upper().strip()
        iso2 = (
            tags.get("ISO3166-1:alpha2")
            or (iso3166_2[:2] if re.match(r"^[A-Z]{2}-", iso3166_2) else "")
        ).upper().strip()
        if not re.match(r"^[A-Z]{2}$", iso2):
            iso2 = inferir_iso2_por_proximidade(lat_c, lng_c)
        if not iso2:
            continue

        caps_reg = []
        for m in el.get("members", []):
            if m.get("type") == "node" and m.get("role") in ("admin_centre", "capital"):
                no = nos_sede.get(m.get("ref"))
                if no:
                    cn = _capital_valida(escolher_nome_pt_osm(no.get("tags", {})))
                    if cn:
                        caps_reg.append({
                            "nome": cn,
                            "lat": round(float(no["lat"]), 4),
                            "lng": round(float(no["lon"]), 4),
                        })

        regioes_por_pais[iso2].append({
            "osm_id": el["id"],
            "adm_lvl": adm_lvl,
            "nome_pt": nome_pt,
            "lat": lat_c,
            "lng": lng_c,
            "capitais": caps_reg,
        })

    features = []
    capitais_nacionais = []
    capitais_regionais = []

    # Exporta Nível 0 (países/territórios) + capital nacional garantida
    for iso2, pinfo in sorted(paises_n0.items()):
        id_n0 = f"osm_{pinfo['osm_id']}"
        features.append({
            "type": "Feature",
            "properties": {
                "id": id_n0,
                "nome": pinfo["nome_pt"].upper(),
                "pais": iso2,
                "nivel": 0,
            },
            "geometry": {"type": "Point", "coordinates": [pinfo["lng"], pinfo["lat"]]},
        })

        caps_p = pinfo["capitais"]
        if not caps_p:
            cid_p = buscar_cidade_proxima(pinfo["lat"], pinfo["lng"], cidades_fallback, raio_max=2.5)
            if cid_p:
                caps_p = [{"nome": cid_p["nome"], "lat": cid_p["lat"], "lng": cid_p["lng"]}]
            else:
                caps_p = [{"nome": pinfo["nome_pt"], "lat": pinfo["lat"], "lng": pinfo["lng"]}]

        for c0 in caps_p[:1]:
            capitais_nacionais.append({
                "iso": iso2,
                "pais": iso2,
                "nome": c0["nome"],
                "lat": c0["lat"],
                "lng": c0["lng"],
            })

    # Exporta regiões administrativas reais por país mapeando níveis presentes sem trava rígida
    for iso2, lista_regs in sorted(regioes_por_pais.items()):
        niveis_osm_presentes = sorted({r["adm_lvl"] for r in lista_regs})
        # Mapeia os níveis presentes no país para níveis lógicos 1, 2, 3 de exibição
        mapa_nivel_logico = {}
        for idx_l, adm_l in enumerate(niveis_osm_presentes[:3]):
            mapa_nivel_logico[adm_l] = idx_l + 1

        vistos_pais = set()
        for r in lista_regs:
            nivel_logico = mapa_nivel_logico.get(r["adm_lvl"])
            if not nivel_logico:
                continue

            nn = normalizar_nome(r["nome_pt"])
            if not nn:
                continue

            chave_dup = (nivel_logico, nn, round(r["lat"], 1), round(r["lng"], 1))
            if chave_dup in vistos_pais:
                continue
            vistos_pais.add(chave_dup)

            id_rotulo = f"r{nivel_logico}_osm_{r['osm_id']}"
            features.append({
                "type": "Feature",
                "properties": {
                    "id": id_rotulo,
                    "nome": r["nome_pt"].upper(),
                    "pais": iso2,
                    "nivel": nivel_logico,
                },
                "geometry": {"type": "Point", "coordinates": [r["lng"], r["lat"]]},
            })

            # Garantia absoluta de capital para toda região administrativa real
            caps_validas = list(r["capitais"])
            if not caps_validas:
                cid_prox = buscar_cidade_proxima(r["lat"], r["lng"], cidades_fallback, raio_max=1.5)
                if cid_prox:
                    caps_validas.append({
                        "nome": cid_prox["nome"],
                        "lat": cid_prox["lat"],
                        "lng": cid_prox["lng"],
                    })
            if not caps_validas:
                caps_validas.append({
                    "nome": r["nome_pt"],
                    "lat": r["lat"],
                    "lng": r["lng"],
                })

            for idx_c, cv in enumerate(caps_validas):
                capitais_regionais.append({
                    "id": f"c{nivel_logico}_osm_{r['osm_id']}_{idx_c}",
                    "ref_rotulo": id_rotulo,
                    "nome": cv["nome"],
                    "pais": iso2,
                    "nivel": nivel_logico,
                    "capital": nivel_logico + 1,
                    "lat": cv["lat"],
                    "lng": cv["lng"],
                })

    with open(ARQUIVO_CACHE_CASCATA, "w", encoding="utf-8") as f_cache:
        json.dump(
            {
                "paises_validos": sorted(paises_n0.keys()),
                "capitais_nacionais": capitais_nacionais,
                "capitais_regionais": capitais_regionais,
            },
            f_cache,
            ensure_ascii=False,
        )

    features.sort(key=lambda x: (x["properties"]["nivel"], x["properties"]["pais"], x["properties"]["nome"]))
    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump({"type": "FeatureCollection", "features": features}, out, ensure_ascii=False, separators=(",", ":"))

    resumo = {n: sum(1 for f in features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    duracao = round(time.time() - t0, 1)
    print(
        f"Concluído v24.0 em {duracao}s: {len(features)} rótulos salvos em {ARQUIVO_SAIDA} {resumo} | "
        f"{len(capitais_regionais)} capitais regionais garantidas.",
        flush=True,
    )


if __name__ == "__main__":
    gerar_geojson()
