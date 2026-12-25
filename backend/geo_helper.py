# -*- coding: utf-8 -*-
"""IP 归属判定助手 (S44 服务器浏览器)
- 后端: ip2region v4 xdb (离线, 内存二分查找)
- 输出: country(中文) / country_code(ISO-2) / flag(emoji) / region(原始)
- 容错: xdb 缺失或损坏 -> lookup 一律返回"未知", 绝不抛异常
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "ip2region"))

# ISO-2 -> (中文名, 英文名) 常用国家对照表 (未列国家沿用 xdb 原生名+代码)
CC_NAMES = {
    "CN": ("中国", "China"), "US": ("美国", "United States"), "GB": ("英国", "United Kingdom"),
    "DE": ("德国", "Germany"), "FR": ("法国", "France"), "NL": ("荷兰", "Netherlands"),
    "BE": ("比利时", "Belgium"), "LU": ("卢森堡", "Luxembourg"), "CH": ("瑞士", "Switzerland"),
    "AT": ("奥地利", "Austria"), "PL": ("波兰", "Poland"), "CZ": ("捷克", "Czechia"),
    "SK": ("斯洛伐克", "Slovakia"), "SI": ("斯洛文尼亚", "Slovenia"), "HR": ("克罗地亚", "Croatia"),
    "RS": ("塞尔维亚", "Serbia"), "RO": ("罗马尼亚", "Romania"), "BG": ("保加利亚", "Bulgaria"),
    "HU": ("匈牙利", "Hungary"), "GR": ("希腊", "Greece"), "IT": ("意大利", "Italy"),
    "ES": ("西班牙", "Spain"), "PT": ("葡萄牙", "Portugal"), "IE": ("爱尔兰", "Ireland"),
    "DK": ("丹麦", "Denmark"), "SE": ("瑞典", "Sweden"), "NO": ("挪威", "Norway"),
    "FI": ("芬兰", "Finland"), "EE": ("爱沙尼亚", "Estonia"), "LV": ("拉脱维亚", "Latvia"),
    "LT": ("立陶宛", "Lithuania"), "UA": ("乌克兰", "Ukraine"), "BY": ("白俄罗斯", "Belarus"),
    "RU": ("俄罗斯", "Russia"), "TR": ("土耳其", "Türkiye"), "MD": ("摩尔多瓦", "Moldova"),
    "GE": ("格鲁吉亚", "Georgia"), "AM": ("亚美尼亚", "Armenia"), "AZ": ("阿塞拜疆", "Azerbaijan"),
    "KZ": ("哈萨克斯坦", "Kazakhstan"), "UZ": ("乌兹别克斯坦", "Uzbekistan"),
    "JP": ("日本", "Japan"), "KR": ("韩国", "South Korea"), "SG": ("新加坡", "Singapore"),
    "HK": ("中国香港", "Hong Kong"), "TW": ("中国台湾", "Taiwan"), "MO": ("中国澳门", "Macao"),
    "IN": ("印度", "India"), "TH": ("泰国", "Thailand"), "VN": ("越南", "Vietnam"),
    "MY": ("马来西亚", "Malaysia"), "ID": ("印度尼西亚", "Indonesia"), "PH": ("菲律宾", "Philippines"),
    "PK": ("巴基斯坦", "Pakistan"), "BD": ("孟加拉国", "Bangladesh"),
    "AU": ("澳大利亚", "Australia"), "NZ": ("新西兰", "New Zealand"),
    "CA": ("加拿大", "Canada"), "MX": ("墨西哥", "Mexico"), "BR": ("巴西", "Brazil"),
    "AR": ("阿根廷", "Argentina"), "CL": ("智利", "Chile"), "CO": ("哥伦比亚", "Colombia"),
    "PE": ("秘鲁", "Peru"), "ZA": ("南非", "South Africa"), "EG": ("埃及", "Egypt"),
    "IL": ("以色列", "Israel"), "AE": ("阿联酋", "United Arab Emirates"), "SA": ("沙特", "Saudi Arabia"),
    "QA": ("卡塔尔", "Qatar"), "KW": ("科威特", "Kuwait"), "IR": ("伊朗", "Iran"),
    "IQ": ("伊拉克", "Iraq"), "MA": ("摩洛哥", "Morocco"), "NG": ("尼日利亚", "Nigeria"),
}


def flag_of(code):
    """ISO-2 -> 国旗 emoji (区域指示符)"""
    if not code or len(code) != 2:
        return ""
    try:
        return "".join(chr(0x1F1E6 + ord(c) - 65) for c in code.upper() if "A" <= c <= "Z")
    except Exception:
        return ""


class GeoEnricher:
    def __init__(self, xdb_path):
        self.xdb_path = xdb_path
        self._searcher = None
        self.version = None
        import ip2region.util as util
        from ip2region import searcher as ip_s
        header = util.load_header_from_file(xdb_path)
        version = util.version_from_header(header)
        self._searcher = ip_s.new_with_vector_index(
            version, xdb_path, util.load_vector_index_from_file(xdb_path))
        self.version = version.name if version else None

    def lookup(self, ip):
        """ip -> {country, country_code, flag, region}; 任何异常回退未知"""
        try:
            if not ip or ":" in ip:
                return {"country": "未知", "country_code": "", "flag": "", "region": ""}
            if ip.startswith(("10.", "192.168.", "172.")) or ip == "127.0.0.1":
                return {"country": "内网", "country_code": "LAN", "flag": "\U0001F3E0", "region": "内网"}
            raw = (self._searcher.search(ip) or "").strip()
            if not raw:
                return {"country": "未知", "country_code": "", "flag": "", "region": ""}
            parts = [p.strip() for p in raw.split("|")]
            code = ""
            if len(parts) >= 5 and parts[-1] and all("A" <= c <= "Z" for c in parts[-1]) and len(parts[-1]) == 2:
                code = parts[-1]
            country_cn = CC_NAMES.get(code, ("", ""))[0]
            if not country_cn:
                # xdb 原生国家名可能是中文或英文, 直接用
                country_cn = parts[0] if parts and parts[0] else "未知"
            return {
                "country": country_cn,
                "country_code": code,
                "flag": flag_of(code),
                "region": raw,
            }
        except Exception:
            return {"country": "未知", "country_code": "", "flag": "", "region": ""}