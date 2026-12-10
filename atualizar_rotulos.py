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


def distancia_km(lat1, lng1, lat2, lng2):
    raio_terra_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(dlambda / 2.0) ** 2)
    )
    return 2.0 * raio_terra_km * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def eh_regiao_administrativa_real(tags, admin_level):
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

    if place in TIPOS_PURAMENTE_LOCAIS or any(t in sinais_texto for t in TIPOS_PURAMENTE_LOCAIS):
        return False

    return admin_level in (3, 4, 5, 6)


def mapear_niveis_logicos_pais(niveis_osm_presentes):
    ordenados = sorted(set(niveis_osm_presentes))
    if not ordenados:
        return {}
    if 4 in ordenados:
        idx4 = ordenados.index(4)
        selecionados = ordenados[idx4 : idx4 + 3]
        if len(selecionados) < 3 and idx4 > 0:
            selecionados = ordenados[max(0, idx4 - 1) : idx4 + 2]
    else:
        selecionados = ordenados[:3]
    return {adm_l: idx + 1 for idx, adm_l in enumerate(selecionados[:3])}


def consultar_web_regiao_e_capital(nome_regiao, dica_pais="", lat=0.0, lng=0.0, cache_web=None):
    """Consulta a web (Wikipedia e geocodificação reversa pública) quando faltar nome em PT, país ou capital."""
    if cache_web is None:
        cache_web = {}
    chave = (normalizar_nome(nome_regiao), normalizar_nome(dica_pais), round(lat, 1), round(lng, 1))
    if chave in cache_web:
        return cache_web[chave]

    resultado = {"nome_pt": "", "capital": "", "pais_nome": ""}

    # 1. Busca na Wikipedia em português para nome oficial em PT e capital/sede
    termo = f"{nome_regiao} {dica_pais}".strip()
    if termo:
        url_search = (
            "https://pt.wikipedia.org/w/api.php?action=query&list=search&srlimit=1&format=json&srsearch="
            + urllib.parse.quote(termo)
        )
        try:
            req = urllib.request.Request(url_search, headers={"User-Agent": "AtlasMundialSeculoXXI/24.2"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            hits = dados.get("query", {}).get("search", [])
            if hits:
                titulo = reparar_mojibake_utf8(hits[0].get("title") or "")
                if titulo:
                    resultado["nome_pt"] = limpar_prefixo_exibicao(re.sub(r"\s*\([^)]*\)", "", titulo).strip())
                url_sum = "https://pt.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(titulo.replace(" ", "_"))
                req_s = urllib.request.Request(url_sum, headers={"User-Agent": "AtlasMundialSeculoXXI/24.2"})
                with urllib.request.urlopen(req_s, timeout=8) as resp_s:
                    resumo = json.loads(resp_s.read().decode("utf-8"))
                extract_limpo = reparar_mojibake_utf8(resumo.get("extract") or "")
                m_cap = re.search(
                    r"(?:capital|sede|subprefeitura|chef-lieu|headquarters|seat)\s+(?:é|is|em|in|:)\s+([A-ZÀ-Ú][a-zà-ÿA-ZÀ-Ú\-]{2,25}(?:\s+[A-ZÀ-Úa-zà-ÿ\-]{2,25})?)",
                    extract_limpo,
                )
                if m_cap:
                    cap_ok = _capital_valida(m_cap.group(1).strip(" .,;()"))
                    if cap_ok:
                        resultado["capital"] = cap_ok
        except Exception:
            pass

    # 2. Consulta reversa na web (Nominatim) caso ainda falte país ou capital/cidade de referência
    if (not resultado["pais_nome"] or not resultado["capital"]) and (lat != 0.0 or lng != 0.0):
        url_rev = (
            f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lng}&zoom=8&accept-language=pt"
        )
        try:
            req_rev = urllib.request.Request(
                url_rev,
                headers={"User-Agent": "AtlasMundialSeculoXXI/24.2 (https://minjoaoperes.github.io)"},
            )
            with urllib.request.urlopen(req_rev, timeout=8) as resp_r:
                dados_r = json.loads(resp_r.read().decode("utf-8"))
            addr = dados_r.get("address") if isinstance(dados_r, dict) else {}
            if isinstance(addr, dict):
                if not resultado["pais_nome"]:
                    resultado["pais_nome"] = reparar_mojibake_utf8(addr.get("country") or "")
                if not resultado["capital"]:
                    for c_key in ("city", "town", "municipality", "county", "state_district"):
                        c_val = _capital_valida(reparar_mojibake_utf8(addr.get(c_key) or ""))
                        if c_val:
                            resultado["capital"] = c_val
                            break
        except Exception:
            pass

    cache_web[chave] = resultado
    return resultado


def consultar_overpass_com_retry(query, idx_inicio=0, timeout=35):
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
    total_ep = len(OVERPASS_ENDPOINTS)
    for tentativa in range(total_ep * 2):
        endpoint = OVERPASS_ENDPOINTS[(idx_inicio + tentativa) % total_ep]
        try:
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={"User-Agent": "AtlasMundialSeculoXXI/24.2"},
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


def buscar_cidade_proxima_km(lat, lng, cidades_fallback, raio_max_km=110.0):
    melhor = None
    melhor_score = None
    for c in cidades_fallback:
        d_km = distancia_km(lat, lng, c["lat"], c["lng"])
        if d_km <= raio_max_km:
            prio_cap = 0 if c["capital_tag"] in ("yes", "2", "4", "5", "6") else 1
            score = (prio_cap, d_km, -c["pop"])
            if melhor_score is None or score < melhor_score:
                melhor_score = score
                melhor = c
    return melhor


def gerar_geojson():
    t0 = time.time()
    rels_osm, nos_sede, cidades_fallback = coletar_dados_unicos_osm()

    paises_n0 = {}
    nome_norm_para_iso = {}
    regioes_por_pais = defaultdict(list)
    cache_web = {}
    consultas_web = 0
    LIMITE_WEB = 400

    for el in rels_osm:
        tags = el.get("tags", {})
        try:
            adm_lvl = int(tags.get("admin_level", "0"))
        except ValueError:
            continue
        if adm_lvl != 2:
            continue

        nome_pt = escolher_nome_pt_osm(tags)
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

        # Se faltar nome ou capital na fonte, consulta a web sem depender apenas de código ISO
        if (not nome_pt or not caps_n0) and consultas_web < LIMITE_WEB:
            info_w = consultar_web_regiao_e_capital(nome_pt or tags.get("name", ""), "", lat_c, lng_c, cache_web)
            consultas_web += 1
            if not nome_pt and info_w.get("nome_pt"):
                nome_pt = info_w["nome_pt"]
            if not caps_n0 and info_w.get("capital"):
                caps_n0.append({"nome": info_w["capital"], "lat": lat_c, "lng": lng_c})

        if not nome_pt:
            continue

        chave_pais = f"OSM_{el['id']}"
        atual = paises_n0.get(chave_pais)
        if atual is None or (not atual["capitais"] and caps_n0):
            paises_n0[chave_pais] = {
                "osm_id": el["id"],
                "iso": chave_pais,
                "nome_pt": nome_pt,
                "lat": lat_c,
                "lng": lng_c,
                "capitais": caps_n0,
            }
            for tag_nome in (nome_pt, tags.get("name", ""), tags.get("name:en", "")):
                nn = normalizar_nome(tag_nome)
                if nn:
                    nome_norm_para_iso[nn] = chave_pais

    paises_coords = [(chave_p, info["lat"], info["lng"]) for chave_p, info in paises_n0.items()]

    def resolver_pais_relacao(tags, nome_reg, lat, lng):
        nonlocal consultas_web
        for chave_pais in ("is_in:country", "addr:country", "is_in"):
            nn_p = normalizar_nome(tags.get(chave_pais, ""))
            if nn_p and nn_p in nome_norm_para_iso:
                return nome_norm_para_iso[nn_p]

        # Recorre à web quando a relação não traz referência clara do país
        if consultas_web < LIMITE_WEB:
            info_w = consultar_web_regiao_e_capital(nome_reg, "", lat, lng, cache_web)
            consultas_web += 1
            nn_w = normalizar_nome(info_w.get("pais_nome", ""))
            if nn_w and nn_w in nome_norm_para_iso:
                return nome_norm_para_iso[nn_w]

        if not paises_coords:
            return ""
        melhor_chave = ""
        menor_km = 999999.0
        for chave_p, plat, plng in paises_coords:
            d_km = distancia_km(lat, lng, plat, plng)
            if d_km < menor_km:
                menor_km = d_km
                melhor_chave = chave_p
        return melhor_chave if menor_km <= 2200.0 else ""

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
        center = el.get("center", {})
        lat_c = round(float(center.get("lat", 0.0)), 4)
        lng_c = round(float(center.get("lon", 0.0)), 4)
        if lat_c == 0.0 and lng_c == 0.0:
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

        if (not nome_pt or not caps_reg) and consultas_web < LIMITE_WEB:
            info_w = consultar_web_regiao_e_capital(nome_pt or tags.get("name", ""), "", lat_c, lng_c, cache_web)
            consultas_web += 1
            if not nome_pt and info_w.get("nome_pt"):
                nome_pt = info_w["nome_pt"]
            if not caps_reg and info_w.get("capital"):
                caps_reg.append({"nome": info_w["capital"], "lat": lat_c, "lng": lng_c})

        if not nome_pt:
            continue

        chave_pais = resolver_pais_relacao(tags, nome_pt, lat_c, lng_c)
        if not chave_pais:
            continue

        regioes_por_pais[chave_pais].append({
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

    for chave_pais, pinfo in sorted(paises_n0.items()):
        id_n0 = f"osm_{pinfo['osm_id']}"
        features.append({
            "type": "Feature",
            "properties": {
                "id": id_n0,
                "nome": pinfo["nome_pt"].upper(),
                "pais": chave_pais,
                "nivel": 0,
            },
            "geometry": {"type": "Point", "coordinates": [pinfo["lng"], pinfo["lat"]]},
        })

        caps_p = pinfo["capitais"]
        if not caps_p:
            cid_p = buscar_cidade_proxima_km(pinfo["lat"], pinfo["lng"], cidades_fallback, raio_max_km=220.0)
            if cid_p:
                caps_p = [{"nome": cid_p["nome"], "lat": cid_p["lat"], "lng": cid_p["lng"]}]
            else:
                caps_p = [{"nome": pinfo["nome_pt"], "lat": pinfo["lat"], "lng": pinfo["lng"]}]

        for c0 in caps_p[:1]:
            capitais_nacionais.append({
                "iso": chave_pais,
                "pais": chave_pais,
                "nome": c0["nome"],
                "lat": c0["lat"],
                "lng": c0["lng"],
            })

    for chave_pais, lista_regs in sorted(regioes_por_pais.items()):
        niveis_osm_presentes = {r["adm_lvl"] for r in lista_regs}
        mapa_nivel_logico = mapear_niveis_logicos_pais(niveis_osm_presentes)
        nome_pais_ref = paises_n0.get(chave_pais, {}).get("nome_pt", "")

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
                    "pais": chave_pais,
                    "nivel": nivel_logico,
                },
                "geometry": {"type": "Point", "coordinates": [r["lng"], r["lat"]]},
            })

            caps_validas = list(r["capitais"])
            if not caps_validas:
                cid_prox = buscar_cidade_proxima_km(r["lat"], r["lng"], cidades_fallback, raio_max_km=110.0)
                if cid_prox:
                    caps_validas.append({
                        "nome": cid_prox["nome"],
                        "lat": cid_prox["lat"],
                        "lng": cid_prox["lng"],
                    })
            if not caps_validas and consultas_web < LIMITE_WEB:
                info_w = consultar_web_regiao_e_capital(r["nome_pt"], nome_pais_ref, r["lat"], r["lng"], cache_web)
                consultas_web += 1
                if info_w.get("capital"):
                    caps_validas.append({
                        "nome": info_w["capital"],
                        "lat": r["lat"],
                        "lng": r["lng"],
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
                    "pais": chave_pais,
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
        f"Concluído v24.2 em {duracao}s: {len(features)} rótulos salvos em {ARQUIVO_SAIDA} {resumo} | "
        f"{len(capitais_regionais)} capitais regionais garantidas | {consultas_web} consultas web.",
        flush=True,
    )


if __name__ == "__main__":
    gerar_geojson()
