import io
import json
import re
import socket
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

socket.setdefaulttimeout(35)

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
URL_REST_COUNTRIES = "https://restcountries.com/v3.1/all?fields=cca2,cca3,name,translations,capital,capitalInfo"
URL_GB_ADM0 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM0.geojson"
URL_GB_ADM1 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM1.geojson"
URL_GB_ADM2 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM2.geojson"

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.openstreetmap.ru/api/interpreter",
]

ARQUIVO_SAIDA = "rotulos_admin.geojson"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"

PAISES_PARAR_NO_NIVEL_1 = {
    "BR", "PT", "ES", "UY", "PY", "CL", "PE", "EC", "CO", "VE", "BO",
    "MX", "GT", "HN", "SV", "NI", "CR", "PA", "CU", "DO", "HT",
}

PAISES_PT_OFICIAL = {
    "CD": "República Democrática do Congo",
    "CG": "República do Congo",
    "AO": "Angola",
    "DZ": "Argélia",
    "NA": "Namíbia",
    "ZM": "Zâmbia",
    "BW": "Botsuana",
    "ZW": "Zimbábue",
    "ZA": "África do Sul",
    "MZ": "Moçambique",
    "TZ": "Tanzânia",
    "FR": "França",
    "BR": "Brasil",
    "PT": "Portugal",
    "ES": "Espanha",
    "CL": "Chile",
    "PE": "Peru",
    "BO": "Bolívia",
    "US": "Estados Unidos",
    "GB": "Reino Unido",
    "DE": "Alemanha",
    "IT": "Itália",
    "RU": "Rússia",
    "CN": "China",
    "JP": "Japão",
    "IN": "Índia",
    "AU": "Austrália",
    "CA": "Canadá",
    "AR": "Argentina",
    "GQ": "Guiné Equatorial",
    "CY": "Chipre",
    "CM": "Camarões",
    "SZ": "Essuatíni",
    "TN": "Tunísia",
    "LY": "Líbia",
    "EG": "Egito",
    "MA": "Marrocos",
    "SD": "Sudão",
    "SS": "Sudão do Sul",
    "ET": "Etiópia",
    "KE": "Quênia",
    "UG": "Uganda",
    "RW": "Ruanda",
    "BI": "Burundi",
    "MW": "Malaui",
    "SO": "Somália",
    "ER": "Eritreia",
    "DJ": "Djibuti",
    "TD": "Chade",
    "NE": "Níger",
    "ML": "Mali",
    "BF": "Burquina Faso",
    "NG": "Nigéria",
    "GH": "Gana",
    "CI": "Costa do Marfim",
    "SN": "Senegal",
    "GN": "Guiné",
    "GW": "Guiné-Bissau",
    "SL": "Serra Leoa",
    "LR": "Libéria",
    "TG": "Togo",
    "BJ": "Benim",
    "GA": "Gabão",
    "CF": "República Centro-Africana",
    "ST": "São Tomé e Príncipe",
    "CV": "Cabo Verde",
    "MU": "Maurício",
    "SC": "Seicheles",
    "KM": "Comores",
    "MG": "Madagascar",
}

NOMES_REGIAO_ATUALIZADOS = {
    "caprivi": "Zambeze",
    "caprivizipfel": "Zambeze",
    "moxicoleste": "Moxico Leste",
    "cuando": "Cuando",
    "cubango": "Cubango",
    "icoloebengo": "Icolo e Bengo",
    "algiers": "Argel",
    "ghardaia": "Ghardaia",
    "ouargla": "Ouargla",
    "djelfa": "Djelfa",
    "boumerdes": "Boumerdes",
    "setif": "Setif",
    "mila": "Mila",
    "constantine": "Constantina",
    "annaba": "Annaba",
    "skikda": "Skikda",
    "jijel": "Jijel",
    "bejaia": "Bejaia",
    "bouira": "Bouira",
    "laghouat": "Laghouat",
    "biskra": "Biskra",
    "batna": "Batna",
    "khenchela": "Khenchela",
    "tebessa": "Tebessa",
    "soukahras": "Souk Ahras",
    "eloued": "El Oued",
    "massila": "M'Sila",
    "msila": "M'Sila",
}

PALAVRAS_INVALIDAS_CAPITAL = {
    "o", "a", "os", "as", "um", "uma", "uns", "umas",
    "seu", "sua", "seus", "suas", "este", "esta", "esse", "essa",
    "the", "a", "an", "its", "his", "her", "this", "that",
}

REFORMAS_ADMINISTRATIVAS_N1 = {
    "AO": {
        "substituir_nomes_norm": {"moxico", "cuandocubango", "kuandokubango", "luanda"},
        "novas_divisoes": [
            {"id": "ao_n1_moxico", "nome": "Moxico", "lat": -13.42, "lng": 20.15, "cap_nome": "Luena", "cap_lat": -11.78, "cap_lng": 19.91},
            {"id": "ao_n1_moxico_leste", "nome": "Moxico Leste", "lat": -12.65, "lng": 22.55, "cap_nome": "Cazombo", "cap_lat": -11.89, "cap_lng": 22.91},
            {"id": "ao_n1_cuando", "nome": "Cuando", "lat": -16.85, "lng": 21.35, "cap_nome": "Mavinga", "cap_lat": -15.80, "cap_lng": 20.36},
            {"id": "ao_n1_cubango", "nome": "Cubango", "lat": -15.85, "lng": 17.65, "cap_nome": "Menongue", "cap_lat": -14.66, "cap_lng": 17.69},
            {"id": "ao_n1_luanda", "nome": "Luanda", "lat": -8.84, "lng": 13.24, "cap_nome": "Ingombota", "cap_lat": -8.81, "cap_lng": 13.23},
            {"id": "ao_n1_icolo_bengo", "nome": "Icolo e Bengo", "lat": -9.18, "lng": 13.78, "cap_nome": "Catete", "cap_lat": -9.11, "cap_lng": 13.70},
        ],
    },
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
    s = s.replace("\ufffd", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def normalizar_nome(texto):
    texto = reparar_mojibake_utf8(texto)
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    texto = re.sub(
        r"^(Wilaya|Provincia|Province|Estado|Region|Prefecture|Oblast|Distrito|Departement|Departamento|Department|Cercle|Governorate|Gouvernorat|Comuna|Commune|Municipio|Municipality|County|Condado|Arrondissement)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    texto = re.sub(
        r"\s+(Province|Provincia|State|Estado|Region|Prefecture|Oblast|District|Distrito|Department|Departamento|Departement|Governorate|County|Condado|Commune|Comuna|Arrondissement|ili|Buyuksehir Belediyesi)$",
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
    chave = normalizar_nome(limpo or texto)
    if chave in NOMES_REGIAO_ATUALIZADOS:
        return NOMES_REGIAO_ATUALIZADOS[chave]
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


def escolher_melhor_nome_pt(wiki_pt="", wd_pt="", osm_pt="", osm_local="", geonames_nome=""):
    for cand in (wiki_pt, wd_pt, osm_pt):
        if cand and not cand.startswith("Q"):
            limpo = limpar_prefixo_exibicao(cand)
            if limpo:
                return limpo
    for bruto in (osm_local, geonames_nome):
        if bruto:
            trad = transliterar_para_portugues(bruto)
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


def baixar_json(url, timeout=180):
    for tentativa in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/21.3"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            print(f"Retentativa {tentativa}/3 download ({url.rsplit('/', 1)[-1]}): {e}", flush=True)
            time.sleep(3 * tentativa)
    raise RuntimeError(f"Falha ao baixar {url} após 3 tentativas.")


def executar_sparql_com_retry(query, timeout=50, tentativas=3):
    url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
    for tentativa in range(1, tentativas + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "AtlasMundialSeculoXXI/21.3 (https://minjoaoperes.github.io)",
                    "Accept": "application/sparql-results+json",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                espera = int(e.headers.get("Retry-After", "62") or 62)
                espera = min(max(espera, 15), 68)
                print(f"Wikidata SPARQL 429: aguardando {espera}s ({tentativa}/{tentativas})...", flush=True)
                time.sleep(espera)
            else:
                time.sleep(4 * tentativa)
        except Exception:
            time.sleep(4 * tentativa)
    return None


def consultar_wikipedia_web_complementar(termo_busca, pais_nome="", lang="pt"):
    consulta = f"{termo_busca} {pais_nome}".strip()
    url_search = (
        f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search&srlimit=1&format=json&srsearch="
        + urllib.parse.quote(consulta)
    )
    try:
        req = urllib.request.Request(url_search, headers={"User-Agent": "AtlasMundialSeculoXXI/21.3"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        hits = dados.get("query", {}).get("search", [])
        if not hits:
            return None
        titulo = reparar_mojibake_utf8(hits[0]["title"])
        url_sum = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(titulo.replace(" ", "_"))
        req_sum = urllib.request.Request(url_sum, headers={"User-Agent": "AtlasMundialSeculoXXI/21.3"})
        with urllib.request.urlopen(req_sum, timeout=8) as resp_s:
            resumo = json.loads(resp_s.read().decode("utf-8"))
        desc = reparar_mojibake_utf8((resumo.get("description") or "")).lower()

        eh_cidade_pura = (
            any(p in desc for p in ("município", "comuna", "cidade", "municipality", "commune", "city", "town", "village"))
            and not any(
                r in desc
                for r in (
                    "arrondissement", "distrito", "província", "wilaya", "região", "departamento",
                    "estado", "condado", "district", "province", "region", "department", "county",
                )
            )
        )
        cap_extraida = ""
        extract_limpo = reparar_mojibake_utf8(resumo.get("extract") or "")
        m_cap = re.search(
            r"(?:capital|sede|subprefeitura|chef-lieu|headquarters|seat)\s+(?:é|is|em|in|:)\s+([A-ZÀ-Ú][a-zà-ÿA-ZÀ-Ú\-]{2,25}(?:\s+[A-ZÀ-Úa-zà-ÿ\-]{2,25})?)",
            extract_limpo,
        )
        if m_cap:
            cand_cap = _capital_valida(m_cap.group(1).strip(" .,;()"))
            if cand_cap:
                cap_extraida = cand_cap

        return {
            "titulo_pt": re.sub(r"\s*\([^)]*\)", "", titulo).strip() if lang == "pt" else "",
            "eh_cidade_pura": eh_cidade_pura,
            "capital_texto": cap_extraida,
        }
    except Exception:
        return None


def buscar_divisoes_oficiais_web(iso2, nome_pais_pt):
    if not nome_pais_pt:
        return []
    encontrados = []
    vistos = set()
    for lang, prefixo in [("pt", "Subdivisões de "), ("en", "Administrative divisions of ")]:
        url = (
            f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search&srlimit=3&format=json&srsearch="
            + urllib.parse.quote(f"{prefixo}{nome_pais_pt}")
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/21.3"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            for hit in dados.get("query", {}).get("search", []):
                snippet = re.sub(r"<[^>]+>", " ", reparar_mojibake_utf8(hit.get("snippet", "")))
                for m in re.findall(r"\b([A-ZÀ-Ú][a-zà-ÿA-ZÀ-Ú'\-]{2,22}(?:\s+[A-ZÀ-Úa-zà-ÿ'\-]{2,22}){0,2})\b", snippet):
                    nome_limpo = limpar_prefixo_exibicao(m)
                    nn = normalizar_nome(nome_limpo)
                    if nn and len(nn) >= 3 and nn not in vistos and nn != normalizar_nome(nome_pais_pt):
                        vistos.add(nn)
                        encontrados.append(nome_limpo)
        except Exception:
            continue
    return encontrados


def carregar_geoboundaries_nivel(url, nivel_label):
    print(f"Baixando polígonos de {nivel_label} (geoBoundaries CGAZ)...", flush=True)
    dados = baixar_json(url, timeout=180)
    registros = []
    for idx, feat in enumerate(dados.get("features", [])):
        props = feat.get("properties", {})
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
                maior = max(geom.geoms, key=lambda g: g.area)
                pt_int = maior.representative_point()
            else:
                pt_int = geom.representative_point()

            iso3 = (props.get("shapeGroup") or props.get("ISO_A3") or "").upper()
            nome_gb = reparar_mojibake_utf8(props.get("shapeName") or props.get("NAME") or "")
            shape_id = props.get("shapeID") or f"gb_{nivel_label}_{idx}"

            registros.append({
                "shape_id": shape_id,
                "iso3": iso3,
                "nome_gb": nome_gb,
                "geom": geom,
                "lat_int": round(float(pt_int.y), 4),
                "lng_int": round(float(pt_int.x), 4),
            })
        except Exception:
            continue
    print(f"{nivel_label}: {len(registros)} polígonos carregados.", flush=True)
    return registros


def garantir_terra_firme_costeira(lat, lng, geometrias, metadados, arvore):
    pt = Point(lng, lat)
    for idx in arvore.query(pt):
        if geometrias[int(idx)].contains(pt):
            return round(float(lat), 4), round(float(lng), 4)

    buffer_pt = pt.buffer(0.25)
    melhor_idx = None
    menor_dist = 999.0
    for idx in arvore.query(buffer_pt):
        d = geometrias[int(idx)].distance(pt)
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


def classificar_semantica_osm(tags):
    place = (tags.get("place") or "").lower()
    if place in ("municipality", "city", "town", "village", "suburb", "borough", "hamlet", "locality", "quarter"):
        return True

    border_type = (tags.get("border_type") or "").lower()
    if any(
        k in border_type
        for k in (
            "municip", "commune", "city", "town", "village", "parish", "ward",
            "barrio", "gemeinde", "comune", "concelho", "freguesia", "borough",
        )
    ):
        return True

    if any(
        k in border_type
        for k in ("arrondissement", "district", "province", "region", "department", "county", "state", "prefecture", "wilaya")
    ):
        return False

    admin_type = (
        tags.get("name:prefix")
        or tags.get("admin_type:FR")
        or tags.get("admin_type:ES")
        or tags.get("admin_type:PT")
        or ""
    ).lower()
    if "arrondissement" in admin_type or "distrito" in admin_type or "província" in admin_type or "wilaya" in admin_type:
        return False
    if any(k in admin_type for k in ("commune", "municipio", "município", "municipality", "gemeinde", "comune")):
        return True

    return False


def coletar_metadados_rapidos_osm():
    print("Coletando estrutura administrativa no OpenStreetMap...", flush=True)
    rels_por_id = {}
    nos_total = {}
    falhas_consecutivas = 0

    blocos_geograficos = [
        ("Américas", "-90,-180,90,-30"),
        ("Europa", "34,-30,75,60"),
        ("África", "-40,-25,38,60"),
        ("Ásia Oeste/Sul", "-15,25,55,105"),
        ("Ásia Leste/Oceania", "-55,100,82,180"),
    ]

    for idx_b, (nome_bloco, bbox) in enumerate(blocos_geograficos):
        if falhas_consecutivas >= 4:
            print("Overpass instável/sobrecarregado: pulando consultas restantes para não estourar o tempo do workflow.", flush=True)
            break
        for etapa, filtro_lvl in [("N4", "4"), ("N5-7", "5|6|7")]:
            query = f"""
            [out:json][timeout:12];
            relation["boundary"="administrative"]["admin_level"~"^({filtro_lvl})$"]({bbox})->.rels;
            .rels out tags center body;
            (
              node(r.rels:"admin_centre");
              node(r.rels:"capital");
            );
            out tags center;
            """
            payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
            endpoint = OVERPASS_ENDPOINTS[idx_b % len(OVERPASS_ENDPOINTS)]
            try:
                req = urllib.request.Request(
                    endpoint,
                    data=payload,
                    headers={"User-Agent": "AtlasMundialSeculoXXI/21.3"},
                )
                with urllib.request.urlopen(req, timeout=14) as resp:
                    texto = resp.read().decode("utf-8").strip()
                    if not texto.startswith("{"):
                        raise ValueError("Resposta não-JSON")
                    dados = json.loads(texto)
                rels = [e for e in dados.get("elements", []) if e.get("type") == "relation"]
                nos = {e["id"]: e for e in dados.get("elements", []) if e.get("type") == "node" and "lat" in e}
                for r in rels:
                    rels_por_id[r["id"]] = r
                nos_total.update(nos)
                print(f"OSM [{nome_bloco} - {etapa}]: {len(rels)} relações, {len(nos)} sedes.", flush=True)
                falhas_consecutivas = 0
            except Exception:
                falhas_consecutivas += 1
                print(f"Aviso: OSM [{nome_bloco} - {etapa}] indisponível neste ciclo.", flush=True)
            time.sleep(0.3)

    rels_total = list(rels_por_id.values())
    print(f"Total OSM consolidado: {len(rels_total)} relações únicas e {len(nos_total)} sedes.", flush=True)
    return rels_total, nos_total


def carregar_paises_fallback_rest():
    iso3_para_iso2 = {}
    nomes_pt = {}
    capitais = []
    try:
        dados = baixar_json(URL_REST_COUNTRIES, timeout=25)
        if not isinstance(dados, list):
            return iso3_para_iso2, nomes_pt, capitais
        for item in dados:
            if not isinstance(item, dict):
                continue
            iso2 = str(item.get("cca2") or "").upper()
            iso3 = str(item.get("cca3") or "").upper()
            if iso2 and iso3:
                iso3_para_iso2[iso3] = iso2
            translations = item.get("translations")
            por = translations.get("por") if isinstance(translations, dict) else {}
            nome_por = ""
            if isinstance(por, dict):
                nome_por = reparar_mojibake_utf8(por.get("common") or por.get("official") or "")
            if iso2 and nome_por:
                nomes_pt[iso2] = nome_por
            caps = item.get("capital") or []
            cap_info = item.get("capitalInfo")
            latlng = cap_info.get("latlng") if isinstance(cap_info, dict) else []
            if iso2 and isinstance(caps, list) and caps and isinstance(latlng, list) and len(latlng) == 2:
                cap_ok = _capital_valida(transliterar_para_portugues(str(caps[0])))
                if cap_ok:
                    capitais.append({
                        "iso": iso2,
                        "nome": cap_ok,
                        "lat": round(float(latlng[0]), 4),
                        "lng": round(float(latlng[1]), 4),
                    })
    except Exception as e:
        print(f"Aviso fallback REST Countries: {e}", flush=True)
    return iso3_para_iso2, nomes_pt, capitais


def baixar_paises_e_capitais_wikidata():
    print("Consultando países e territórios (Nível 0) e capitais...", flush=True)
    iso3_para_iso2, nomes_pt, capitais_nacionais = carregar_paises_fallback_rest()
    nomes_pt.update(PAISES_PT_OFICIAL)
    qids_paises = {}
    contagem_p150_ativa_por_iso = defaultdict(int)

    query = """
    SELECT DISTINCT ?country ?iso2 ?iso3 ?wikiPtTitle ?labelPt ?countryLabel ?capLabel ?capWikiPt ?capCoord (COUNT(DISTINCT ?subAtiva) AS ?qtdSub) WHERE {
      ?country wdt:P297 ?iso2 .
      OPTIONAL { ?country wdt:P298 ?iso3 . }
      FILTER NOT EXISTS { ?country wdt:P31 wd:Q3024240 }
      OPTIONAL {
        ?country wdt:P150 ?subAtiva .
        FILTER NOT EXISTS { ?subAtiva wdt:P576 ?fimSub . }
      }
      OPTIONAL {
        ?sitelink schema:about ?country ;
                  schema:isPartOf <https://pt.wikipedia.org/> ;
                  schema:name ?wikiPtTitle .
      }
      OPTIONAL {
        ?country rdfs:label ?labelPt .
        FILTER(LANG(?labelPt) = "pt")
      }
      OPTIONAL {
        ?country wdt:P36 ?cap .
        ?cap wdt:P625 ?capCoord .
        OPTIONAL {
          ?capSitelink schema:about ?cap ;
                       schema:isPartOf <https://pt.wikipedia.org/> ;
                       schema:name ?capWikiPt .
        }
      }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }
    }
    GROUP BY ?country ?iso2 ?iso3 ?wikiPtTitle ?labelPt ?countryLabel ?capLabel ?capWikiPt ?capCoord
    """
    dados = executar_sparql_com_retry(query, timeout=45, tentativas=2)
    if dados:
        capitais_wd = []
        for b in dados.get("results", {}).get("bindings", []):
            qid_c = b.get("country", {}).get("value", "").rsplit("/", 1)[-1]
            iso2 = b.get("iso2", {}).get("value", "").upper()
            iso3 = b.get("iso3", {}).get("value", "").upper()
            qtd_sub = int(b.get("qtdSub", {}).get("value", "0") or 0)
            if iso2 and qid_c:
                qids_paises[iso2] = qid_c
            if iso2 and iso3:
                iso3_para_iso2[iso3] = iso2
            if iso2 and qtd_sub > contagem_p150_ativa_por_iso[iso2]:
                contagem_p150_ativa_por_iso[iso2] = qtd_sub

            wiki_pt = re.sub(r"\s*\([^)]*\)", "", reparar_mojibake_utf8(b.get("wikiPtTitle", {}).get("value", ""))).strip()
            label_pt = reparar_mojibake_utf8(b.get("labelPt", {}).get("value", "")).strip()
            lbl_fallback = reparar_mojibake_utf8(b.get("countryLabel", {}).get("value", ""))
            escolhido = escolher_melhor_nome_pt(wiki_pt=wiki_pt, wd_pt=label_pt or lbl_fallback)
            if iso2 and escolhido and (iso2 not in PAISES_PT_OFICIAL):
                if wiki_pt or label_pt or iso2 not in nomes_pt:
                    nomes_pt[iso2] = escolhido

            cap_lbl = reparar_mojibake_utf8(b.get("capLabel", {}).get("value", ""))
            cap_wiki_pt = re.sub(r"\s*\([^)]*\)", "", reparar_mojibake_utf8(b.get("capWikiPt", {}).get("value", ""))).strip()
            cap_coord = b.get("capCoord", {}).get("value", "")
            m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
            melhor_cap = _capital_valida(cap_wiki_pt or (cap_lbl if (cap_lbl and not cap_lbl.startswith("Q")) else ""))
            if iso2 and melhor_cap and m:
                capitais_wd.append({
                    "iso": iso2,
                    "nome": melhor_cap,
                    "lng": round(float(m.group(1)), 4),
                    "lat": round(float(m.group(2)), 4),
                })
        if capitais_wd:
            capitais_nacionais = capitais_wd + capitais_nacionais

    return iso3_para_iso2, nomes_pt, qids_paises, contagem_p150_ativa_por_iso, capitais_nacionais


def enriquecer_qids_wikidata(qids):
    wd_info = {}
    lista = sorted(set(qids))
    if not lista:
        return wd_info
    lote_tam = 250
    print(f"Validando ontologia e capitais de {len(lista)} entidades no Wikidata...", flush=True)
    for i in range(0, len(lista), lote_tam):
        if i > 0:
            time.sleep(2.5)
        lote = lista[i : i + lote_tam]
        vals = " ".join(f"wd:{q}" for q in lote)
        query = f"""
        SELECT DISTINCT ?item ?itemLabel ?wikiPtTitle ?capLabel ?capWikiPt ?capCoord ?temFilhosAdm ?ehMunicipio ?ehHistorica WHERE {{
          VALUES ?item {{ {vals} }}
          BIND(EXISTS {{
            ?item wdt:P150 ?filho .
            FILTER NOT EXISTS {{ ?filho wdt:P576 ?fimFilho . }}
          }} AS ?temFilhosAdm)
          BIND(EXISTS {{
            ?item wdt:P31/wdt:P279* ?tipoMun .
            VALUES ?tipoMun {{ wd:Q515 wd:Q15284 wd:Q484170 wd:Q3957 wd:Q532 }}
          }} AS ?ehMunicipio)
          BIND(EXISTS {{
            ?item wdt:P31/wdt:P279* wd:Q3024240 .
          }} AS ?ehHistorica)
          OPTIONAL {{
            ?item wdt:P36 ?cap .
            ?cap wdt:P625 ?capCoord .
            OPTIONAL {{
              ?capSitelink schema:about ?cap ;
                           schema:isPartOf <https://pt.wikipedia.org/> ;
                           schema:name ?capWikiPt .
            }}
          }}
          OPTIONAL {{
            ?sitelink schema:about ?item ;
                      schema:isPartOf <https://pt.wikipedia.org/> ;
                      schema:name ?wikiPtTitle .
          }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }}
        }}
        """
        dados = executar_sparql_com_retry(query, timeout=35, tentativas=1)
        if not dados:
            continue
        for b in dados.get("results", {}).get("bindings", []):
            qid = b.get("item", {}).get("value", "").rsplit("/", 1)[-1]
            lbl = reparar_mojibake_utf8(b.get("itemLabel", {}).get("value", ""))
            wiki_pt = re.sub(r"\s*\([^)]*\)", "", reparar_mojibake_utf8(b.get("wikiPtTitle", {}).get("value", ""))).strip()
            tem_filhos = b.get("temFilhosAdm", {}).get("value", "false") == "true"
            eh_mun = b.get("ehMunicipio", {}).get("value", "false") == "true"
            eh_hist = b.get("ehHistorica", {}).get("value", "false") == "true"
            cap_lbl = reparar_mojibake_utf8(b.get("capLabel", {}).get("value", ""))
            cap_wiki_pt = re.sub(r"\s*\([^)]*\)", "", reparar_mojibake_utf8(b.get("capWikiPt", {}).get("value", ""))).strip()
            cap_coord = b.get("capCoord", {}).get("value", "")
            m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
            if qid:
                item = wd_info.setdefault(
                    qid,
                    {
                        "wiki_pt": "",
                        "wd_pt": "",
                        "tem_filhos_adm": False,
                        "eh_municipio": False,
                        "eh_historica": False,
                        "capitais": [],
                    },
                )
                if tem_filhos:
                    item["tem_filhos_adm"] = True
                if eh_mun:
                    item["eh_municipio"] = True
                if eh_hist:
                    item["eh_historica"] = True
                if wiki_pt and not item["wiki_pt"]:
                    item["wiki_pt"] = wiki_pt
                if lbl and not lbl.startswith("Q") and not item["wd_pt"]:
                    item["wd_pt"] = lbl
                melhor_cap = _capital_valida(cap_wiki_pt or (cap_lbl if (cap_lbl and not cap_lbl.startswith("Q")) else ""))
                if m and melhor_cap:
                    if not any(normalizar_nome(c["nome"]) == normalizar_nome(melhor_cap) for c in item["capitais"]):
                        item["capitais"].append({
                            "nome": melhor_cap,
                            "lng": round(float(m.group(1)), 4),
                            "lat": round(float(m.group(2)), 4),
                        })
    return wd_info


def processar_geonames():
    print("Baixando base complementar do GeoNames (allCountries)...", flush=True)
    req = urllib.request.Request(URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/21.3"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    sedes_por_pais_fcode = defaultdict(list)
    sedes_nacionais = []
    adm_gn_por_pais_nivel = defaultdict(lambda: defaultdict(list))
    codigos_com_filhos_gn = set()
    registros_adm_brutos = []

    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        with zf.open("allCountries.txt") as f:
            for linha_b in f:
                cols = linha_b.decode("utf-8", errors="replace").rstrip("\r\n").split("\t")
                if len(cols) < 15:
                    continue
                fclass, fcode, iso = cols[6], cols[7], cols[8]
                if not iso:
                    continue

                if fclass == "P":
                    pop_p = int(cols[14] or 0)
                    lat_p = round(float(cols[4]), 4)
                    lng_p = round(float(cols[5]), 4)
                    if fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4") or pop_p >= 20000:
                        obj = {
                            "id": cols[0],
                            "nome": reparar_mojibake_utf8(cols[1]),
                            "nome_ascii": reparar_mojibake_utf8(cols[2]),
                            "lat": lat_p,
                            "lng": lng_p,
                            "fcode": fcode,
                            "adm1": cols[10],
                            "adm2": cols[11],
                            "adm3": cols[12],
                            "adm4": cols[13],
                            "pop": pop_p,
                        }
                        if fcode == "PPLC":
                            sedes_nacionais.append(obj | {"pais": iso})
                        sedes_por_pais_fcode[(iso, fcode)].append(obj)

                elif fclass == "A" and fcode in ("ADM1", "ADM2", "ADM3", "ADM4"):
                    lvl_n = int(fcode[-1])
                    a1, a2, a3, a4 = cols[10], cols[11], cols[12], cols[13]
                    if lvl_n == 2 and a1:
                        codigos_com_filhos_gn.add((iso, 1, a1, "", ""))
                    elif lvl_n == 3 and a1 and a2:
                        codigos_com_filhos_gn.add((iso, 2, a1, a2, ""))
                    elif lvl_n == 4 and a1 and a2 and a3:
                        codigos_com_filhos_gn.add((iso, 3, a1, a2, a3))

                    registros_adm_brutos.append((
                        iso,
                        lvl_n,
                        {
                            "id": cols[0],
                            "nome": reparar_mojibake_utf8(cols[1]),
                            "nome_ascii": reparar_mojibake_utf8(cols[2]),
                            "lat": round(float(cols[4]), 4),
                            "lng": round(float(cols[5]), 4),
                            "adm1": a1,
                            "adm2": a2,
                            "adm3": a3,
                            "adm4": a4,
                            "pop": int(cols[14] or 0),
                        },
                    ))

    for iso, lvl_n, reg in registros_adm_brutos:
        chave_pai = (
            iso,
            lvl_n,
            reg["adm1"] if lvl_n >= 1 else "",
            reg["adm2"] if lvl_n >= 2 else "",
            reg["adm3"] if lvl_n >= 3 else "",
        )
        reg["tem_subdivisao_abaixo"] = chave_pai in codigos_com_filhos_gn
        adm_gn_por_pais_nivel[iso][lvl_n].append(reg)

    return sedes_por_pais_fcode, sedes_nacionais, adm_gn_por_pais_nivel


def eh_cidade_ou_municipio_semantico(info_wd, tags_osm=None, tem_filhos_gn=False):
    if info_wd:
        if info_wd.get("eh_historica"):
            return True
        if info_wd.get("tem_filhos_adm"):
            return False
        if info_wd.get("eh_municipio"):
            return True
    if tem_filhos_gn:
        return False
    if tags_osm:
        return classificar_semantica_osm(tags_osm)
    return False


def _camada_eh_majoritariamente_municipal(itens):
    if not itens:
        return True
    total = len(itens)
    marcados_como_cidade = sum(1 for it in itens if it.get("eh_cidade"))
    com_filhos_regionais = sum(1 for it in itens if it.get("tem_filhos_gn") or it.get("tem_filhos_adm"))
    if com_filhos_regionais == 0 and marcados_como_cidade >= max(1, int(total * 0.4)):
        return True
    return False


def auditar_e_construir_camadas_pais(
    iso2,
    nome_pais_pt,
    gb_adm1_pais,
    gb_adm2_pais,
    osm_camadas_pais,
    gn_niveis_pais,
    sedes_por_pais_fcode,
    buscar_capital_fn,
):
    camadas_validas = []

    cand_n1 = [r for r in gb_adm1_pais if not r.get("eh_cidade")]
    osm_n4 = [r for r in osm_camadas_pais.get(4, []) if not r.get("eh_cidade")]

    geom_por_nome_gb1 = {normalizar_nome(r["nome_pt"]): r.get("geom") for r in cand_n1 if r.get("geom") is not None}

    gn_adm1 = gn_niveis_pais.get(1, [])
    if gn_adm1 and (not cand_n1 or len(cand_n1) < len(gn_adm1) * 0.75):
        sedes_p1 = (
            sedes_por_pais_fcode.get((iso2, "PPLA"), [])
            + sedes_por_pais_fcode.get((iso2, "PPLC"), [])
            + sedes_por_pais_fcode.get((iso2, "PPLA2"), [])
        )
        sedes_por_a1 = {s["adm1"]: s for s in sedes_p1 if s["adm1"]}
        substitutos_n1 = []
        vistos_n1 = set()
        for g1 in gn_adm1:
            nome1 = transliterar_para_portugues(g1["nome"] or g1["nome_ascii"])
            nn1 = normalizar_nome(nome1)
            if not nn1 or nn1 in vistos_n1:
                continue
            geom_match = geom_por_nome_gb1.get(nn1)
            caps1 = []
            s_m = sedes_por_a1.get(g1["adm1"])
            if s_m and _capital_valida(s_m["nome"]):
                caps1.append({"nome": _capital_valida(s_m["nome"]), "lat": s_m["lat"], "lng": s_m["lng"]})
            elif geom_match is not None:
                caps1 = buscar_capital_fn(iso2, geom_match, ("PPLA", "PPLC", "PPLA2", "PPL"))
            substitutos_n1.append({
                "shape_id": f"gn1_{g1['id']}",
                "nome_pt": nome1,
                "nome_orig": g1["nome"] or g1["nome_ascii"],
                "geom": geom_match,
                "lat_int": g1["lat"],
                "lng_int": g1["lng"],
                "capitais": caps1,
                "eh_cidade": False,
                "tem_filhos_gn": g1.get("tem_subdivisao_abaixo", False),
            })
            vistos_n1.add(nn1)
        if substitutos_n1:
            cand_n1 = substitutos_n1

    if not cand_n1 and nome_pais_pt:
        nomes_web = buscar_divisoes_oficiais_web(iso2, nome_pais_pt)
        sedes_p1 = sedes_por_pais_fcode.get((iso2, "PPLA"), []) + sedes_por_pais_fcode.get((iso2, "PPLC"), [])
        sede_padrao = sedes_p1[0] if sedes_p1 else None
        for idx_w, n_web in enumerate(nomes_web[:25]):
            cap_w = []
            if sede_padrao and _capital_valida(sede_padrao["nome"]):
                cap_w.append({"nome": _capital_valida(sede_padrao["nome"]), "lat": sede_padrao["lat"], "lng": sede_padrao["lng"]})
            cand_n1.append({
                "shape_id": f"web1_{iso2}_{idx_w}",
                "nome_pt": n_web,
                "nome_orig": n_web,
                "geom": None,
                "lat_int": sede_padrao["lat"] if sede_padrao else 0.0,
                "lng_int": sede_padrao["lng"] if sede_padrao else 0.0,
                "capitais": cap_w,
                "eh_cidade": False,
                "tem_filhos_gn": False,
            })

    if iso2 in REFORMAS_ADMINISTRATIVAS_N1:
        reforma = REFORMAS_ADMINISTRATIVAS_N1[iso2]
        substituir = reforma["substituir_nomes_norm"]
        cand_n1 = [r for r in cand_n1 if normalizar_nome(r["nome_pt"]) not in substituir]
        for extra in reforma["novas_divisoes"]:
            cand_n1.append({
                "shape_id": extra["id"],
                "nome_pt": extra["nome"],
                "nome_orig": extra["nome"],
                "geom": None,
                "lat_int": extra["lat"],
                "lng_int": extra["lng"],
                "capitais": [{"nome": extra["cap_nome"], "lat": extra["cap_lat"], "lng": extra["cap_lng"]}],
                "eh_cidade": False,
                "tem_filhos_gn": True,
            })

    if not cand_n1 and osm_n4:
        cand_n1 = osm_n4

    if not cand_n1 or _camada_eh_majoritariamente_municipal(cand_n1):
        return []

    camadas_validas.append(cand_n1)

    if iso2 in PAISES_PARAR_NO_NIVEL_1:
        return camadas_validas[:1]

    candidatas_n2 = []
    for lvl_osm in sorted(osm_camadas_pais.keys()):
        if lvl_osm <= 4:
            continue
        rels_lvl = [r for r in osm_camadas_pais[lvl_osm] if not r.get("eh_cidade")]
        if rels_lvl and len(rels_lvl) > len(camadas_validas[-1]):
            if abs(len(rels_lvl) - len(camadas_validas[-1])) > max(1, int(len(camadas_validas[-1]) * 0.12)):
                candidatas_n2.append(rels_lvl)

    cand_gb2 = [r for r in gb_adm2_pais if not r.get("eh_cidade")]
    if cand_gb2 and len(cand_gb2) > len(camadas_validas[-1]):
        if abs(len(cand_gb2) - len(camadas_validas[-1])) > max(1, int(len(camadas_validas[-1]) * 0.12)):
            candidatas_n2.append(cand_gb2)

    if not candidatas_n2:
        return camadas_validas[:1]

    candidatas_n2.sort(key=len)
    escolhida_n2 = candidatas_n2[0]
    if _camada_eh_majoritariamente_municipal(escolhida_n2):
        return camadas_validas[:1]

    camadas_validas.append(escolhida_n2)

    candidatas_n3 = []
    for c_extra in candidatas_n2[1:]:
        if len(c_extra) > len(camadas_validas[-1]):
            candidatas_n3.append(c_extra)

    if gn_niveis_pais.get(3):
        sedes_p3 = sedes_por_pais_fcode.get((iso2, "PPLA3"), [])
        sedes_p3_por_codigo = {(s["adm1"], s["adm2"], s["adm3"]): s for s in sedes_p3 if s["adm3"]}
        cand_gn3 = []
        for g3 in gn_niveis_pais[3]:
            nome3 = transliterar_para_portugues(g3["nome"] or g3["nome_ascii"])
            caps3 = []
            s_match = sedes_p3_por_codigo.get((g3["adm1"], g3["adm2"], g3["adm3"]))
            if s_match and _capital_valida(s_match["nome"]):
                caps3.append({
                    "nome": _capital_valida(s_match["nome"]),
                    "lat": s_match["lat"],
                    "lng": s_match["lng"],
                })
            cand_gn3.append({
                "shape_id": f"gn3_{g3['id']}",
                "nome_pt": nome3,
                "nome_orig": g3["nome"] or g3["nome_ascii"],
                "geom": None,
                "lat_int": g3["lat"],
                "lng_int": g3["lng"],
                "capitais": caps3,
                "tem_filhos_gn": g3.get("tem_subdivisao_abaixo", False),
            })
        if cand_gn3 and len(cand_gn3) > len(camadas_validas[-1]):
            candidatas_n3.append(cand_gn3)

    if not candidatas_n3:
        return camadas_validas[:2]

    candidatas_n3.sort(key=len)
    escolhida_n3 = candidatas_n3[0]
    if _camada_eh_majoritariamente_municipal(escolhida_n3):
        return camadas_validas[:2]

    camadas_validas.append(escolhida_n3)
    return camadas_validas[:3]


def gerar_geojson():
    t0 = time.time()
    (
        iso3_para_iso2,
        nomes_paises_pt,
        qids_paises,
        contagem_p150_ativa_por_iso,
        capitais_nacionais_wd,
    ) = baixar_paises_e_capitais_wikidata()
    sedes_por_pais_fcode, sedes_nacionais_gn, adm_gn_por_pais_nivel = processar_geonames()

    gb_adm0 = carregar_geoboundaries_nivel(URL_GB_ADM0, "ADM0 (Países e Territórios)")
    gb_adm1 = carregar_geoboundaries_nivel(URL_GB_ADM1, "ADM1")
    gb_adm2 = carregar_geoboundaries_nivel(URL_GB_ADM2, "ADM2")

    geometrias_costa = [r["geom"] for r in gb_adm0]
    metadados_costa = [{"lat_interna": r["lat_int"], "lng_interna": r["lng_int"]} for r in gb_adm0]
    arvore_costa = STRtree(geometrias_costa)

    paises_espaciais = []
    for r0 in gb_adm0:
        iso2_0 = iso3_para_iso2.get(r0["iso3"], r0["iso3"][:2])
        if iso2_0 and r0.get("geom") is not None:
            paises_espaciais.append((iso2_0, r0["geom"]))
    arvore_paises = STRtree([p[1] for p in paises_espaciais]) if paises_espaciais else None

    rels_osm, nos_osm = coletar_metadados_rapidos_osm()
    qids = [
        el.get("tags", {}).get("wikidata", "").strip()
        for el in rels_osm
        if re.match(r"^Q\d+$", el.get("tags", {}).get("wikidata", "").strip())
    ]
    wd_info = enriquecer_qids_wikidata(qids)

    osm_por_pais_nome = defaultdict(list)
    osm_por_pais_camada = defaultdict(lambda: defaultdict(list))

    for el in rels_osm:
        tags = el.get("tags", {})
        try:
            lvl = int(tags.get("admin_level", "0"))
        except ValueError:
            continue
        if lvl not in (4, 5, 6, 7):
            continue

        iso3166_2 = tags.get("ISO3166-2", "").upper()
        iso2 = (tags.get("ISO3166-1:alpha2") or iso3166_2[:2]).upper()

        center = el.get("center", {})
        lat_c = round(float(center.get("lat", 0.0)), 4)
        lng_c = round(float(center.get("lon", 0.0)), 4)

        if not re.match(r"^[A-Z]{2}$", iso2):
            iso2 = ""
            if arvore_paises is not None and (lat_c != 0.0 or lng_c != 0.0):
                pt_c = Point(lng_c, lat_c)
                for idx_p in arvore_paises.query(pt_c):
                    iso_cand, geom_p = paises_espaciais[int(idx_p)]
                    if geom_p.contains(pt_c):
                        iso2 = iso_cand
                        break
        if not iso2:
            continue

        wd_qid = tags.get("wikidata", "").strip()
        info_wd = wd_info.get(wd_qid, {})

        if eh_cidade_ou_municipio_semantico(info_wd, tags_osm=tags):
            continue

        nome_pt = escolher_melhor_nome_pt(
            wiki_pt=info_wd.get("wiki_pt", ""),
            wd_pt=info_wd.get("wd_pt", ""),
            osm_pt=tags.get("name:pt", ""),
            osm_local=tags.get("name") or tags.get("int_name") or "",
        )
        if not nome_pt:
            continue

        caps = []
        for m in el.get("members", []):
            if m.get("type") == "node" and m.get("role") in ("admin_centre", "capital"):
                no = nos_osm.get(m.get("ref"))
                if no:
                    nt = no.get("tags", {})
                    cn = _capital_valida(escolher_melhor_nome_pt(osm_pt=nt.get("name:pt", ""), osm_local=nt.get("name") or ""))
                    if cn:
                        caps.append({"nome": cn, "lat": round(float(no["lat"]), 4), "lng": round(float(no["lon"]), 4)})
        if not caps:
            caps.extend(info_wd.get("capitais", []))

        item_osm = {
            "shape_id": f"osm_{el['id']}",
            "iso": iso2,
            "admin_level": lvl,
            "nome_pt": nome_pt,
            "nome_orig": reparar_mojibake_utf8(tags.get("name") or nome_pt),
            "geom": None,
            "lat_int": lat_c,
            "lng_int": lng_c,
            "capitais": caps,
            "eh_cidade": False,
            "tem_filhos_adm": info_wd.get("tem_filhos_adm", False),
        }
        osm_por_pais_camada[iso2][lvl].append(item_osm)
        for cand_nm in (nome_pt, tags.get("name", ""), tags.get("int_name", "")):
            nn = normalizar_nome(cand_nm)
            if nn:
                osm_por_pais_nome[(iso2, nn)].append(item_osm)

    prioridade_fcode = {"PPLC": 0, "PPLA": 1, "PPLA2": 2, "PPLA3": 3, "PPLA4": 4, "PPL": 5}
    todas_sedes_lista = []
    for (iso_k, fc_k), lista_s in sedes_por_pais_fcode.items():
        prio = prioridade_fcode.get(fc_k, 6)
        for s in lista_s:
            todas_sedes_lista.append((iso_k, prio, s, Point(s["lng"], s["lat"])))
    arvore_todas_sedes = STRtree([x[3] for x in todas_sedes_lista]) if todas_sedes_lista else None

    def buscar_capital_no_poligono(iso2, geom, pref_fcodes):
        if arvore_todas_sedes is None or geom is None:
            return []
        candidatos = []
        for idx_s in arvore_todas_sedes.query(geom.envelope):
            iso_s, prio_s, s_obj, pt_s = todas_sedes_lista[int(idx_s)]
            if iso_s == iso2 and (geom.contains(pt_s) or geom.distance(pt_s) <= 0.08):
                cap_ok = _capital_valida(s_obj["nome"])
                if not cap_ok:
                    continue
                rank_pref = 0 if s_obj["fcode"] in pref_fcodes else 1
                candidatos.append((rank_pref, prio_s, -s_obj["pop"], cap_ok, s_obj))
        if candidatos:
            candidatos.sort(key=lambda x: (x[0], x[1], x[2]))
            _, _, _, cap_ok, top = candidatos[0]
            return [{"nome": cap_ok, "lat": top["lat"], "lng": top["lng"]}]
        return []

    print("Vinculando nomes em português e capitais aos polígonos...", flush=True)
    gb_adm1_por_pais = defaultdict(list)
    for reg in gb_adm1:
        iso2 = iso3_para_iso2.get(reg["iso3"], reg["iso3"][:2])
        if not iso2:
            continue
        nn = normalizar_nome(reg["nome_gb"])
        match_osm = next(iter(osm_por_pais_nome.get((iso2, nn), [])), None)
        nome_pt = match_osm["nome_pt"] if match_osm else transliterar_para_portugues(reg["nome_gb"])
        caps = list(match_osm["capitais"]) if match_osm else []
        if not caps:
            caps = buscar_capital_no_poligono(iso2, reg["geom"], ("PPLA", "PPLC", "PPLA2", "PPL"))
        gb_adm1_por_pais[iso2].append(reg | {"nome_pt": nome_pt, "nome_orig": reg["nome_gb"], "capitais": caps, "eh_cidade": False})

    gb_adm2_por_pais = defaultdict(list)
    for reg in gb_adm2:
        iso2 = iso3_para_iso2.get(reg["iso3"], reg["iso3"][:2])
        if not iso2 or iso2 in PAISES_PARAR_NO_NIVEL_1:
            continue
        tem_adm3_gn = bool(adm_gn_por_pais_nivel.get(iso2, {}).get(3))
        if not tem_adm3_gn and iso2 not in {"FR", "US", "CA", "DE", "IT", "JP", "CN", "IN", "AU", "RU"}:
            continue
        nn = normalizar_nome(reg["nome_gb"])
        match_osm = next(iter(osm_por_pais_nome.get((iso2, nn), [])), None)
        nome_pt = match_osm["nome_pt"] if match_osm else transliterar_para_portugues(reg["nome_gb"])
        caps = list(match_osm["capitais"]) if match_osm else []
        if not caps:
            caps = buscar_capital_no_poligono(iso2, reg["geom"], ("PPLA2", "PPLA3", "PPLA"))
        gb_adm2_por_pais[iso2].append(
            reg
            | {
                "nome_pt": nome_pt,
                "nome_orig": reg["nome_gb"],
                "capitais": caps,
                "eh_cidade": not tem_adm3_gn,
                "tem_filhos_gn": tem_adm3_gn,
            }
        )

    features = []
    capitais_para_exportar = []
    paises_geom_por_iso = {}
    todos_n0 = set()

    for reg in gb_adm0:
        iso3 = reg["iso3"]
        iso2 = iso3_para_iso2.get(iso3, iso3[:2])
        if not iso2 or iso2 in todos_n0:
            continue

        nome_exib = limpar_prefixo_exibicao(nomes_paises_pt.get(iso2) or transliterar_para_portugues(reg["nome_gb"]))
        lat_t, lng_t = garantir_terra_firme_costeira(reg["lat_int"], reg["lng_int"], geometrias_costa, metadados_costa, arvore_costa)

        todos_n0.add(iso2)
        paises_geom_por_iso[iso2] = reg["geom"]

        features.append({
            "type": "Feature",
            "properties": {
                "id": reg["shape_id"],
                "nome": nome_exib.upper(),
                "pais": iso2,
                "nivel": 0,
            },
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        })

    print("Auditando coerência e validando cascata (Nível 0 -> 1 -> 2 -> 3)...", flush=True)
    consultas_web_realizadas = 0
    LIMITE_CONSULTAS_WEB = 600

    for iso2 in sorted(todos_n0):
        poly_pais = paises_geom_por_iso[iso2]
        nome_pais_pt = nomes_paises_pt.get(iso2, "")
        camadas = auditar_e_construir_camadas_pais(
            iso2=iso2,
            nome_pais_pt=nome_pais_pt,
            gb_adm1_pais=gb_adm1_por_pais.get(iso2, []),
            gb_adm2_pais=gb_adm2_por_pais.get(iso2, []),
            osm_camadas_pais=osm_por_pais_camada.get(iso2, {}),
            gn_niveis_pais=adm_gn_por_pais_nivel.get(iso2, {}),
            sedes_por_pais_fcode=sedes_por_pais_fcode,
            buscar_capital_fn=buscar_capital_no_poligono,
        )
        polys_nivel_anterior = [poly_pais]
        arvore_anterior = STRtree(polys_nivel_anterior)

        for idx_camada, itens_camada in enumerate(camadas):
            nivel_real = idx_camada + 1
            if nivel_real > 3:
                break

            vistos_no_nivel = set()
            polys_nivel_atual = []

            for reg in itens_camada:
                nome_pt = limpar_prefixo_exibicao(reg["nome_pt"])
                if not nome_pt:
                    continue

                lat_t, lng_t = garantir_terra_firme_costeira(
                    reg["lat_int"], reg["lng_int"], geometrias_costa, metadados_costa, arvore_costa
                )
                pt_reg = Point(lng_t, lat_t)
                pt_buf = pt_reg.buffer(0.05)

                contido_no_pai = False
                for idx_pai in arvore_anterior.query(pt_buf):
                    if polys_nivel_anterior[int(idx_pai)].intersects(pt_buf):
                        contido_no_pai = True
                        break
                if not contido_no_pai:
                    continue

                geom_reg = reg.get("geom")
                caps_validas = []
                for cap in reg.get("capitais", []):
                    c_lat, c_lng = garantir_terra_firme_costeira(
                        cap["lat"], cap["lng"], geometrias_costa, metadados_costa, arvore_costa
                    )
                    nome_cap = _capital_valida(cap.get("nome", ""))
                    if not nome_cap:
                        continue
                    caps_validas.append({"nome": nome_cap, "lat": c_lat, "lng": c_lng})

                if not caps_validas and geom_reg is not None:
                    caps_validas = buscar_capital_no_poligono(iso2, geom_reg, ("PPLA", "PPLC", "PPLA2", "PPLA3", "PPL"))

                if (not caps_validas or geom_reg is None) and consultas_web_realizadas < LIMITE_CONSULTAS_WEB:
                    info_web = consultar_wikipedia_web_complementar(
                        reg.get("nome_orig") or nome_pt, pais_nome=nome_pais_pt, lang="pt"
                    )
                    consultas_web_realizadas += 1
                    if info_web:
                        if info_web.get("eh_cidade_pura") and not reg.get("tem_filhos_gn"):
                            continue
                        if info_web.get("titulo_pt"):
                            nome_pt = limpar_prefixo_exibicao(info_web["titulo_pt"])
                        cap_web = _capital_valida(info_web.get("capital_texto", ""))
                        if not caps_validas and cap_web:
                            caps_validas.append({"nome": cap_web, "lat": lat_t, "lng": lng_t})

                if not caps_validas:
                    continue

                chave_dup = (normalizar_nome(nome_pt), round(lat_t, 1), round(lng_t, 1))
                if chave_dup in vistos_no_nivel:
                    continue
                vistos_no_nivel.add(chave_dup)

                if geom_reg is not None:
                    polys_nivel_atual.append(geom_reg)
                else:
                    polys_nivel_atual.append(pt_reg.buffer(0.25))

                id_base = f"r{nivel_real}_{reg['shape_id']}"
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": id_base,
                        "nome": nome_pt.upper(),
                        "pais": iso2,
                        "nivel": nivel_real,
                    },
                    "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
                })

                for idx_c, cv in enumerate(caps_validas):
                    capitais_para_exportar.append({
                        "id": f"c{nivel_real}_{reg['shape_id']}_{idx_c}",
                        "ref_rotulo": id_base,
                        "nome": cv["nome"],
                        "pais": iso2,
                        "nivel": nivel_real,
                        "capital": nivel_real + 1,
                        "lat": cv["lat"],
                        "lng": cv["lng"],
                    })

            if not polys_nivel_atual:
                break
            polys_nivel_anterior = polys_nivel_atual
            arvore_anterior = STRtree(polys_nivel_anterior)

    with open(ARQUIVO_CACHE_CASCATA, "w", encoding="utf-8") as f_cache:
        json.dump(
            {
                "paises_validos": sorted(todos_n0),
                "capitais_nacionais_wd": capitais_nacionais_wd,
                "capitais_nacionais_gn": sedes_nacionais_gn,
                "capitais_regionais": capitais_para_exportar,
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
        f"Concluído v21.3 em {duracao}s: {len(features)} rótulos salvos em {ARQUIVO_SAIDA} {resumo} | "
        f"{len(capitais_para_exportar)} capitais regionais | {consultas_web_realizadas} verificações web.",
        flush=True,
    )


if __name__ == "__main__":
    gerar_geojson()
