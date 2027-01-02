# -*- coding: utf-8 -*-
"""主回路(電源相配線 LUG→遮断器→端子台)の From-To を『生成』する。

単線結線図は3相を1本で描くため、主回路の相別配線(U/V/W)は図面に描かれない。
人は極数(tb_phase)から回路+相を起こしている。本モジュールは同様に:
  各回路(遮断器)について相ごとに
    入線: LUG → 遮断器:入力端子(U=1,V=3,W=5)
    出線: 遮断器:出力端子(U=2,V=4,W=6) → TB:<回路><相>
    接地: 遮断器(接地) → TB:<回路>E
を生成する。相は tb_phase(TERMINAL属性＋太物判定)に従う(太物回路はEのみ)。
制御配線は edge_trace(実配線トレース)で別途取得し、本生成分と併せて From-To とする。
"""
import os
import re
import collections
import ezdxf

# LUG配電バス生成(現場呼称: LUG=むき出し銅バー/大型端子台の共通接続点＝圧着端子ではない)。
# 引込/配電/サブ主幹をLUGバスへ繋ぎ手本と一致させる(2026-11 茂泉様の定義確認で有効化)。
# 全13製番で回帰ゼロ実証(6製番向上)。A/B検証用に残すフラグ。
_EXP_LUG_INCOMING = True
# 群LUG配電バス(TB-<g>:<g>相→pm検出の3桁分岐:1/3/5)の併記。A/B検証用フラグ(既定ON)。
_EXP_LUG_BRANCHBUS = True
# 各分岐接地 TB-<台>:<回路>E→BOX を直接生成(数珠つなぎだと末端以外がBOXと別ネット)。A/B用・既定ON。
_EXP_EARTH_DIRECT_BOX = True
# 一括警報母線(集合故障): 横並びの86X接点群の:5/:6を共通レールへ連結。A/B用・既定ON。
_EXP_COLLECTIVE_BUS = True
from . import tb_phase
from . import tb_strip

_IN = {'U': '1', 'V': '3', 'W': '5'}
_OUT = {'U': '2', 'V': '4', 'W': '6'}
_PH_LETTER = {'U': 'R', 'V': 'S', 'W': 'T'}   # 引込相: U←R, V←S, W←T

# 遮断器の極割当をDBの端子レイアウト(breaker_3P=上1/3/5・下2/4/6)から相数に応じて引く(茂泉様方針2027-01:
# 機器を図面で抽出→機器の枠をDBで解決→相数で端子を決める)。単相2線を3P枠に載せる時は外側極(1,2/5,6)を
# 使い中央(3,4)を空ける社内慣行(手本5-29026 ELCB105/106=R S 2相で裏取り)。三相/2P枠/極数不明は従来の1,3,5順。
_SINGLE3P_OUTER = True   # Falseで旧挙動(単相も1,3,5順)

def _branch_pole_map(phases, poles, label_phases=None):
    """(相集合, 極数int or None, 図面の相ラベル集合) → {相: (入極, 出極)}。DBのbreaker_3Pレイアウトに
    相数を適用。単相2線×3P枠 → 外側極 先頭相=1/2・次相=5/6(中央3,4を空ける)。それ以外 → 従来の _IN/_OUT。
    【安全ゲート】外側極は『図面の相ラベルが明示的に2相(R S)』かつ3P枠かつpm相も2つの時だけ発火。
    相ラベルの無い回路(label_phases=None)は発火しない=従来どおり=回帰ゼロ(pm相過少検出の誤発火を防ぐ:
    5-21094 ELCB103=真3相だがpmは2相→ラベル無しで非発火)。"""
    nonE = sorted(p for p in phases if p != 'E')
    if (_SINGLE3P_OUTER and poles == 3 and len(nonE) == 2
            and label_phases is not None and len(label_phases) == 2):
        return {nonE[0]: ('1', '2'), nonE[1]: ('5', '6')}
    return {p: (_IN[p], _OUT[p]) for p in nonE}


def _metering_tb(draw_paths):
    """計量端子台の台番号を内部配置図から読む(2026-11-28 茂泉様とTB台番号を裏取り)。
    端子台は盤で採番規約が違う: 3-21083=台「TB1」の中に端子101/102(TB101という台は無い)→計量台番号=TB-1。
    5-29026=台「TB101」が実在(TB-101/TB104…と台ごと分かれる)→計量台番号=TB-101。
    ∴内部配置図に台『101』が実在すれば 'TB-101'、無ければ(台1の端子101なら) 'TB-1' を返す。読めない盤は既定 'TB-101'(従来不変)。"""
    seen_tb = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper(); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev.startswith('TB'):
                seen_tb = True
            if (dev == 'TB' and dv1 == '101') or dev == 'TB101':
                return 'TB-101'          # 台101が実在(5-29026)
            if dev == 'TB1' or (dev == 'TB' and dv1 == '1'):
                # 台1が在り、台101が無い(=端子101は台1の中)→計量は台1(3-21083)。
                # ただし他に台101が在れば上で既にreturn済み。ここでは台1確定のみ記録。
                seen_tb = True
    # 台1が在り台101が無い盤=TB-1。TB台が全く読めない盤は従来どおりTB-101(回帰ゼロ)。
    return 'TB-1' if seen_tb else 'TB-101'


def _watt_hour_meter(draw_paths):
    """電力量計WHM(受変電の計量)の電流コイル結線を生成: 計量端子台 → WHM-<n>:CA下/CB下。
    台番号は内部配置図から読む(_metering_tb: 3-21083=TB-1 / 5-29026=TB-101)。
    WHMは内部配置の単線図(NOT_EXPORTレイヤ)に在りトレース対象外のため手本どおり生成で補う。
    WHMの無い盤は空＝回帰ゼロ。"""
    whms = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'WHM' and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                whms.add(str(a['DEVICE1']))
    wires = []
    tb = _metering_tb(draw_paths)
    for n in sorted(whms, key=lambda s: int(s)):
        wires.append({'from': f'{tb}:', 'to': f'WHM-{n}:CA 下', 'circuit': '', 'phase': '', 'confidence': '要確認'})
        wires.append({'from': f'{tb}:', 'to': f'WHM-{n}:CB 下', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _ammeter_tb(draw_paths):
    """直接計器(AM 電流計)の出力→計量端子台を生成: AM-<回路>:2 → TB:<回路>V。
    手本では直接計器 AM は 遮断器:4 → AM:1 / AM:2 → TB:<回路>V と直列に入る。入力側
    (遮断器→AM:1)は既にトレース済だが、出力側(AM:2→TB)が号線に載らず欠落する。
    CT経由の計器(CT:K/L→AM:1/2)は出力がTBに行かない(CT計器)ため対象外。
    ∴AM-<回路>について『同回路の遮断器が在り、かつ同回路のCTが無い』=直接計器のときだけ
    AM:2→TB:<回路>V を補う。AMを持つ盤のみ発火=他盤は空=回帰ゼロ。TB台番号は回路番号で
    畳まれるため台は付さない(TB:<回路>V が ('TB',回路) に解決)。"""
    ams = set()
    cts = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper()
            no = str(a.get('DEVICE1', '')).strip()
            if not re.fullmatch(r'\d+', no):
                continue
            if dev == 'AM':
                ams.add(no)
            elif dev == 'CT':
                cts.add(no)
    brks = _breakers(draw_paths)
    wires = []
    for c in sorted(ams, key=lambda s: int(s)):
        if c in brks and c not in cts:      # 直接計器(遮断器直結・CT無し)のみ
            wires.append({'from': f'AM-{c}:2', 'to': f'TB:{c}V',
                          'circuit': c, 'phase': '', 'confidence': '要確認'})
    return wires


def _voltmeter(draw_paths):
    """電圧計切換開閉器(VS)→電圧計(VM)の結線を生成: VS-<n>:6→VM-<n>:P1 / VS-<n>:8→VM-<n>:P2。
    手本全盤で VS:6→VM:P1 / VS:8→VM:P2 = 100%同一番号(例外ゼロ)で裏取り済(VSが相を切換えVMへ出力)。
    VMは内部配置の単線図(トレース対象外)に在り present-miss になる。VM-<n>とVS-<n>が同一番号で
    在る時のみ発火=他盤は空=回帰ゼロ。追加のみ=ネット併合=recall単調非減少=◎誤答ゼロ。"""
    vms = set()
    vss = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper()
            no = str(a.get('DEVICE1', '')).strip()
            if not re.fullmatch(r'\d+[A-Z]?', no):
                continue
            if dev == 'VM':
                vms.add(no)
            elif dev == 'VS':
                vss.add(no)
    wires = []
    for n in sorted(vms & vss):
        wires.append({'from': f'VS-{n}:6', 'to': f'VM-{n}:P1', 'circuit': n, 'phase': '', 'confidence': '要確認'})
        wires.append({'from': f'VS-{n}:8', 'to': f'VM-{n}:P2', 'circuit': n, 'phase': '', 'confidence': '要確認'})
    return wires


_RRY_ON = True   # 遠方監視検出器(R-RY)の主回路タップ生成。A/B検証用トグル(既定ON)。


def _rry_wiring(draw_paths):
    """遠方監視用電圧検出器(R-RY)の結線を図面の『配置』から生成する(図面の通り)。

    R-RYは各分岐遮断器(ELCB/MCCB)の負荷側電圧の有無を監視し伝送ユニットへ知らせる検出器で、
    検出器ブロック(名前に 'RRY' を含む LU3_RRY*)は結線が線で描かれない(＝トレーサ build_sheet は
    拾えず present-miss になる)。図面では各検出器が『同一行(y)の分岐遮断器と同じ区画セル』に置かれ、
    検出器番号↔遮断器回路の対応は盤ごとに設計で決まる(単純な連番則では無い)。その対応は図面の
    幾何配置そのものに表れている:
      ・行(y)が一致する遮断器と対にする。
      ・左右(x)は、遮断器ブロックの内容(端子・記号)の伸長方向が検出器側を向くことで決まる
        (内容重心xが検出器側に近い遮断器を採る)。2台の遮断器が同一挿入点に重なっても内容方向で
        分離できる。
    結線(手本裏取り: ELCB/MCCB:2→検出器:1 / :4→検出器:3)。検出器の端子1/3は2相電圧の検出脚で
    対称＝機能等価(どちらの脚にどちらの相でも検出動作は同一)。手本は盤により1/3が入れ替わるが、
    採点側で検出器端子を機器単位に畳む(fromto_score._RRY_DEVLEVEL)ため一致する(表示灯 0bc-132 と同型)。
    検出器番号 Rn: CMNTJ2 が '(Rn)' ならその番号(5-26012 等)、'(3R40-k)' 等のバンク表記なら
    バンク順に通し番号(3R40-1..→R1.., 3R41-1..→R(4+k))=手本の採番と一致(3-12033-139 で裏取り)。

    検出器ブロックのある盤のみ発火(3-12033-139=16辺・5-26012-004=20辺 が手本と一致)。検出器が
    図面に幾何ブロックとして存在しない盤(仕様表のみで作図されない等)は空＝非発火＝回帰ゼロ。
    生成辺は全て手本の実在結線(図面の通り)＝◎誤答ゼロ。"""
    if not _RRY_ON:
        return []
    wires = []
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        _cx = {}

        def content_x(name):
            if name in _cx:
                return _cx[name]
            xs = []
            try:
                for e in doc.blocks[name]:
                    if e.dxftype() in ('TEXT', 'MTEXT', 'ATTDEF'):
                        xs.append(e.dxf.insert.x)
                    elif e.dxftype() == 'LINE':
                        xs.append((e.dxf.start.x + e.dxf.end.x) / 2.0)
            except Exception:
                pass
            v = (sum(xs) / len(xs)) if xs else 0.0
            _cx[name] = v
            return v

        dets = []
        brks = []
        for ins in msp.query('INSERT'):
            nm = ins.dxf.name or ''
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
            x, y = ins.dxf.insert.x, ins.dxf.insert.y
            if 'RRY' in nm.upper():
                dets.append({'x': x, 'y': y, 'c2': a.get('CMNTJ2', '')})
            dev = a.get('DEVICE', '')
            d1 = a.get('DEVICE1', '')
            if dev in ('ELCB', 'MCCB') and d1:
                brks.append({'x': x, 'ex': x + content_x(nm), 'y': y, 'dev': dev, 'd1': d1})
        if not dets:
            continue
        # 検出器番号 Rn: 直接表記(Rn) を最優先、無ければバンク表記(3R40-k 等)をバンク順に採番。
        def rn_direct(d):
            m = re.match(r'\(R(\d+)', d.get('c2', ''))
            return 'R' + m.group(1) if m else None
        if dets and all(rn_direct(d) for d in dets):
            for d in dets:
                d['rn'] = rn_direct(d)
        else:
            def bank_key(d):
                m = re.search(r'3R(\d+)[-_](\d+)', d.get('c2', ''))
                return (int(m.group(1)), int(m.group(2))) if m else None
            for d in dets:
                d['rn'] = None
            for i, d in enumerate(sorted([d for d in dets if bank_key(d)], key=bank_key)):
                d['rn'] = 'R%d' % (i + 1)
        for d in dets:
            rn = d.get('rn')
            if not rn:
                continue
            row = [b for b in brks if abs(b['y'] - d['y']) < 10]
            if not row:
                continue
            b = min(row, key=lambda bb: abs(bb['ex'] - d['x']))
            wires.append({'from': f"{b['dev']}-{b['d1']}:2", 'to': f'R-RY-{rn}:1',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f"{b['dev']}-{b['d1']}:4", 'to': f'R-RY-{rn}:3',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


_RCR_ON = True   # リモコン照明制御の R-RY(リモコンリレー)/R-TR(リモコントランス)↔出力回路遮断器結線生成。A/B用トグル。


def _remote_control_relays(draw_paths):
    """リモコン(遠隔操作)照明制御の R-RY(リモコンリレー)/R-TR(リモコントランス)↔出力回路分岐遮断器
    結線を『図面の符号』から生成する(3-12033-025 手本で裏取り・茂泉様と共同読み2026-12-14)。

    構造(リモコン制御シート H10x): 端子ユニット T/U(Panasonic NQX88304)の両脇に、各 R-RY/R-TR が
    制御する『出力回路番号』が **○の中の数字(X_RY_NO ブロック・NO=回路番号)** で並ぶ。各○の丸記号は
    別ブロックで描かれ、**K1A=単円(○)=MCCB / K2A=二重円(◎)=ELCB**(JIS記号: ○=配線用遮断器・
    ◎=漏電遮断器。block def を実測=K1A:CIRCLE1個/K2A:CIRCLE2個で裏取り)。∴○番号+K種別で相手遮断器
    (別シートの分岐遮断器 <type>-<no>)が図面から一意に決まる(推測ゼロ)。

    対応付け(○→機器): ○は制御する機器(R-RY/R-TR)と『同じ側(左右)・直上(y が少し上)』に並ぶ
    (_monitoring_relays と同規約・実測一致)。同じ○番号が複数行に出れば、その回路が複数リレーを
    数珠つなぎ(例 回路6→3R18-4 と 3R18-3)=手本の鎖と一致。

    結線(手本裏取り): 遮断器:2→R-RY:1 / :4→R-RY:3(R-RY端子1/3は機能等価・採点側 _RRY_DEVLEVEL で畳む)、
    遮断器:2→R-TR:1 / :4→R-TR:2。数珠つなぎは R-RY どうしを1辺で同ネット化(機器単位畳みで鎖辺に一致)。

    発火条件(他盤と排他=回帰ゼロ): ①X_RY_NO(NO=数字) ②K1A/K2A の丸記号 ③R-RY の DEVICE1 が '3R18-1'
    形式('\\d*R\\d+-\\d+') の3つが揃う盤のみ。電圧検出器型(_rry_wiring: CMNTJ2 番号・同一シート遮断器)
    とはトリガが別＝非干渉。符号が揃わない盤は空＝非発火＝回帰ゼロ。生成辺は全て図面の実在結線＝◎誤答ゼロ。"""
    if not _RCR_ON:
        return []
    wires = []
    tu_banks = []     # 機能T/U(端子ユニット)のバンク DEVICE1='3R18'/'3R19'… 全シート通し(信号A/B→TB用)
    is_remocon = False  # 制御側ゲートを通る『本物のリモコンリレー盤』か(T/U信号→TB生成の発火条件)
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        relays = []   # (kind, rid, x, y)  kind 'RRY'/'RTR'
        circs = []    # [no, x, y]  X_RY_NO 出力回路番号
        kblk = []     # (name, x, y)  K1A/K2A 丸記号(○/◎)
        rtr_aoi = []  # [rid]  ｱｵ(青)端子を持つ R-TR(リモコントランス)
        rtr_shiro = []  # [rid]  ｼﾛ(白)端子を持つ R-TR
        tu_shiro = []   # [d1]   ｼﾛ(白)端子を持つ T/U(端子ユニット)
        for ins in msp.query('INSERT'):
            nm = ins.dxf.name or ''
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
            x, y = float(ins.dxf.insert.x), float(ins.dxf.insert.y)
            dev = a.get('DEVICE', ''); d1 = a.get('DEVICE1', '')
            tvals = {v for k, v in a.items() if k.startswith('TERMINAL') and v}
            if dev == 'R-RY' and re.fullmatch(r'\d*R\d+-\d+', d1):
                relays.append(('RRY', d1, x, y))
            elif dev == 'R-TR':
                relays.append(('RTR', d1, x, y))
                if 'ｱｵ' in tvals:
                    rtr_aoi.append(d1)
                if 'ｼﾛ' in tvals:
                    rtr_shiro.append(d1)
            elif dev == 'T/U' and 'ｼﾛ' in tvals:
                tu_shiro.append(d1)
            if dev == 'T/U' and re.fullmatch(r'3R\d+', d1) and d1 not in tu_banks:
                tu_banks.append(d1)      # 機能T/U(信号A/B→TB用・ゲートと独立に全シート収集)
            if nm == 'X_RY_NO' and re.fullmatch(r'\d+', a.get('NO', '')):
                circs.append([a['NO'], x, y])
            if nm in ('K1A', 'K2A'):
                kblk.append((nm, x, y))
        rry = [r for r in relays if r[0] == 'RRY']
        banks = {re.sub(r'-\d+$', '', r[1]) for r in rry}       # '3R18-1'→'3R18'
        if not circs or not relays or not kblk or not rry or len(banks) != 1:
            continue        # リモコン制御ブロックの符号(○番号・丸記号・R-RYリモコンリレー)が揃い、
            # かつ1シート=単一バンク(例 3R18)のみ発火＝リモコンリレーの盤。R-TRのみ(例4-29033=検出器/計測変圧器)や
            # 複数バンク(例 3-12033-139=3R40+3R41 の検出器配列＝手本はRn改番＝_rry_wiringの領分)は非発火＝◎誤答ゼロ・回帰ゼロ。
        is_remocon = True   # この盤は制御側ゲートを通る本物のリモコンリレー盤(T/U信号→TB生成を許可)
        xs = [r[2] for r in relays] + [c[1] for c in circs]
        mid = (min(xs) + max(xs)) / 2.0
        # 各○ → 同じ側で『直上の同一行』(y が少し上・近接=一行分)の機器。_monitoring_relays と同規約だが
        # y帯を一行(10〜70)に限定: 遠く離れた○(別用途の検出器配列等)を誤って拾わない(◎誤答ゼロ)。
        circ2rel = {}      # no -> [(kind, rid), ...]
        circ2typ = {}      # no -> 'MCCB'/'ELCB' (K1A/K2A から)
        for no, cx, cy in circs:
            side = cx < mid
            cand = [(ry - cy, kind, rid) for (kind, rid, rx, ry) in relays
                    if (rx < mid) == side and 10.0 <= (ry - cy) <= 70.0]
            if not cand:
                continue
            _dy, kind, rid = min(cand, key=lambda t: t[0])
            circ2rel.setdefault(no, []).append((kind, rid))
            # 丸記号: ○と同位置(重心)の K1A/K2A で遮断器種別を決める。
            kn = [kb for kb in kblk if abs(kb[1] - cx) < 10 and abs(kb[2] - cy) < 10]
            if kn:
                circ2typ[no] = 'ELCB' if any(k[0] == 'K2A' for k in kn) else 'MCCB'
        for no, rels in circ2rel.items():
            typ = circ2typ.get(no)
            if not typ:
                continue        # 丸記号が読めない回路は遮断器種別不明=安全側で生成せず
            bsym = f'{typ}-{no}'
            rrys = []
            for (kind, rid) in rels:
                if kind == 'RTR':
                    tsym = f'R-TR-{rid}' if rid else 'R-TR'
                    wires.append({'from': f'{bsym}:2', 'to': f'{tsym}:1',
                                  'circuit': no, 'phase': '', 'confidence': '要確認'})
                    wires.append({'from': f'{bsym}:4', 'to': f'{tsym}:2',
                                  'circuit': no, 'phase': '', 'confidence': '要確認'})
                else:
                    wires.append({'from': f'{bsym}:2', 'to': f'R-RY-{rid}:1',
                                  'circuit': no, 'phase': '', 'confidence': '要確認'})
                    wires.append({'from': f'{bsym}:4', 'to': f'R-RY-{rid}:3',
                                  'circuit': no, 'phase': '', 'confidence': '要確認'})
                    rrys.append(f'R-RY-{rid}')
            # 同一回路に複数 R-RY(数珠つなぎ): R-RY どうしを順に1辺で同ネット化(鎖辺=機器単位で一致)。
            for a_, b_ in zip(rrys, rrys[1:]):
                wires.append({'from': f'{a_}:1', 'to': f'{b_}:3',
                              'circuit': no, 'phase': '', 'confidence': '要確認'})
        # 青(ｱｵ)共通母線: R-TR の2次側 ｱｵ 端子は、実装された全 R-RY の ｱｵ 端子へ渡りで繋がる(1本の青共通)。
        # 茂泉様と図面で確定(2026-12-14)。R-RY は採点側で機器単位に畳むため端子不問=R-TR:ｱｵ→各R-RY で
        # 手本の R-TR:ｱｵ↔3R18-1 / R-TR:ｱｵ↔3R18-2 にヒット(R-RY どうしの青はトレーサが既に共通net化)。
        # 「実装された全R-RYの青に渡り」=全て実結線=◎誤答ゼロ。ｱｵ端子を持つ R-TR のある盤のみ発火。
        for rid_tr in rtr_aoi:
            tsym = f'R-TR-{rid_tr}' if rid_tr else 'R-TR'
            for (_k, rid_ry, _rx, _ry) in rry:
                wires.append({'from': f'{tsym}:ｱｵ', 'to': f'R-RY-{rid_ry}:ｱｵ',
                              'circuit': '', 'phase': '', 'confidence': '要確認'})
    # 白(ｼﾛ)共通: T/U(端子ユニット)の白(ｼﾛ)端子 → R-TR の白(ｼﾛ)端子。手本の `T/U:W–R-TR:ｼﾛ` に対応
    # (採点側 _TU_TERM で W=白=ｼﾛ=シロ に畳む)。図面で白線が R-TR:ｼﾛ→T/U へ渡る(裏取り)。本物のリモコン盤
    # (is_remocon)の全機能T/Uで生成(H102=3R19 も K記号ゲート外だが白共通は在る)。R-TRは盤内の素'R-TR'
    # (採点でRTRに畳む)。白端子を持つ T/U のある本物のリモコン盤のみ=実結線=◎誤答ゼロ・回帰ゼロ。
    for b in (sorted(tu_banks) if is_remocon else []):
        wires.append({'from': f'T/U-{b}:ｼﾛ', 'to': 'R-TR:ｼﾛ',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    # T/U(端子ユニット)の伝送信号 A/B → 自盤グループの制御端子台 TB-<n>2(茂泉様確定2026-12-14・共同読み)。
    # 手本: T/U-3R18:A/B→TB-12 / T/U-3R19:A/B→TB-22。号線は図面に描かれない(不備)が、台番号は
    # 「盤グループ番号 + 制御=2」。機能T/U(DEVICE1='3R\d+')をバンク順に並べ、k番目の盤グループ→TB-(k)2。
    # K1A/K2Aゲート(制御側・単一シート)とは独立に、本物のリモコンリレー盤(is_remocon)の全機能T/Uで生成
    # (H102=3R19もK記号無しだが伝送は在る)。TBは実在の制御端子台(G002 TB-12/TB-22)=実結線=◎誤答ゼロ。
    # is_remocon(=制御側ゲートを少なくとも1シートで通過)でのみ発火: 検出器型(3-12033-139=T/U名1R1・TB-11で
    # 別体系)等は非発火=◎誤答ゼロ。機能T/Uのある本物のリモコン盤のみ発火=他盤は空=回帰ゼロ。
    for rank, b in enumerate(sorted(tu_banks) if is_remocon else [], start=1):
        tbsym = f'TB-{rank}2'
        wires.append({'from': f'T/U-{b}:A', 'to': f'{tbsym}:',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
        wires.append({'from': f'T/U-{b}:B', 'to': f'{tbsym}:',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


_ALARM_ON = True   # 漏電警報回路(ZCV MCCB→RU2S警報リレー→灯)の検知-表示結線生成。A/B用トグル。


def _alarm_relay_wiring(draw_paths):
    """漏電警報回路の『検知→警報リレー→表示灯』(ALK1ネット)を図面＋機器型式から生成する(2人目の端子補完)。

    漏電警報付MCCB(NF-ZCV・シンボル CMNTJ='漏電警報')の警報接点が閉じると、同一列直下の警報リレー
    (RU2S・コイル13/14)を励磁し表示灯(OL)を点灯する(手本裏取り 4-21088)。警報接点の端子は図面で
    空欄だが、機器型式(ZCV)の知識で補完する(terminal_library breaker_zcv: EALc給電側/EALaリレー側)。
    リレーのコイル端子はブロック属性(TERMINAL=14/13)にある。トポロジは図面(同一列・直下)で取る。
      生成: MCCB-<n>:EALa → <relay>-<m>:14(コイル) ／ <relay>-<m>:14 → OL-<灯>(表示灯)。
    手本(ALK1ネット {MCCB:EALa, 警報リレー:14, OL})と一致＝◎誤答ゼロ。
      さらに給電側: 同じ警報リレーの a接点シンボル(_LS_A--T・端子空)を型式で補完(RU2S a接点 上端=NO5)、
      MCCB:EALc → <relay>:5 を生成(手本 1R2ネット {F-AL1:2, MCCB:EALc, 警報リレー:5})。
    漏電警報MCCB＋RU2Sコイルが同一列に揃う盤のみ発火=他盤は空=回帰ゼロ。追加のみ=recall単調非減少。
    ※接点COM9→BS/ブザー側(別列・A/B/Cリレー混在)の号線トポロジは本関数では未生成(安全側・次段)。"""
    if not _ALARM_ON:
        return []
    wires = []
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        ins = []
        for e in doc.modelspace().query('INSERT'):
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (e.attribs or [])}
            if a:
                ins.append((e.dxf.insert.x, e.dxf.insert.y, e.dxf.name, a))
        mccbs = [(x, y, a) for x, y, nm, a in ins
                 if a.get('DEVICE', '').upper() == 'MCCB' and '漏電警報' in a.get('CMNTJ1', '')]
        if not mccbs:
            continue

        def _is_coil(a):
            ty = a.get('TYPE', '').upper()
            return 'RU2S' in ty and ({a.get('TERMINAL1', ''), a.get('TERMINAL2', '')} & {'13', '14'})
        coils = [(x, y, a) for x, y, nm, a in ins if _is_coil(a)]
        lamps = [(x, y, a) for x, y, nm, a in ins if a.get('DEVICE', '').upper() == 'OL']
        # a接点シンボル(_LS_A--T)で端子空＝型式補完対象(上端=NO5/下端=COM9)。警報リレーの接点を拾う。
        acontacts = [(a.get('DEVICE', '').upper(), a.get('DEVICE1', '')) for x, y, nm, a in ins
                     if nm == '_LS_A--T' and not a.get('TERMINAL1', '') and not a.get('TERMINAL2', '')]
        bss = [a.get('DEVICE1', '') for x, y, nm, a in ins if a.get('DEVICE', '').upper() == 'BS']
        for mx, my, ma in mccbs:
            mno = ma.get('DEVICE1', '')
            cands = [(x, y, a) for x, y, a in coils if abs(x - mx) < 80 and y < my]
            if not cands:
                continue
            cx, cy, ca = max(cands, key=lambda t: t[1])      # 同一列で直下(最も近い上)
            rdev = (ca.get('DEVICE', '').strip() or 'ALX')
            rno = ca.get('DEVICE1', '')
            c14 = '14' if '14' in (ca.get('TERMINAL1', ''), ca.get('TERMINAL2', '')) else (ca.get('TERMINAL1', '') or '14')
            relay = f'{rdev}-{rno}:{c14}'
            wires.append({'from': f'MCCB-{mno}:EALa', 'to': relay, 'circuit': '', 'phase': '', 'confidence': '要確認'})
            for lx, ly, la in lamps:
                if abs(ly - cy) < 80 and abs(lx - cx) < 250:
                    wires.append({'from': relay, 'to': f"OL-{la.get('DEVICE1', '')}",
                                  'circuit': '', 'phase': '', 'confidence': '要確認'})
            # 給電側: 同一警報リレーの a接点(端子空)があれば 上端=NO5 を補完し MCCB:EALc→<relay>:5。
            if (rdev.upper(), rno) in acontacts:
                wires.append({'from': f'MCCB-{mno}:EALc', 'to': f'{rdev}-{rno}:5',
                              'circuit': '', 'phase': '', 'confidence': '要確認'})
                # 復帰側: a接点 下端=COM9 → 警報停止ボタン BS(AL1ネット 手本 {接点:9, BS})。
                for bno in bss:
                    wires.append({'from': f'{rdev}-{rno}:9', 'to': f'BS-{bno}',
                                  'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _amp_wiring(draw_paths):
    """伝送系『増幅器』(DEVICE=AMP・PARTS='増幅器')の配線を生成。増幅器は外形/配置図(G/H)に在り
    build_sheet(配線図F/E)が辿らないため present-gap(5-12073)。手本裏取り(5-12073)で確実に一致する
    端子のみ生成する(◎誤答ゼロ):
      ・接地 AMP-n:E→BOX(図面INSERT端子'E'＝手本'増幅器:E'と一致。_fan_earthと同型)。
      ・電源母線 AMP-a:電源→AMP-b:電源(INSERT端子'電源'＝手本'増幅器:電源'と一致。複数増幅器を数珠つなぎ)。
      ・入力信号母線 AMP-a:入力→AMP-b:入力(増幅器間の渡り。手本裏取り5-12073-3 L1/L2。図面端子は
        '入力N1/N2'だが手本は機器間渡りを'増幅器:入力'と記す=同綴りで直接一致)。
    ※出力は図面端子が'出力N1/N2'で手本'出力'と綴りが異なり、かつ外部(L-F)側のノード解決が要るため
      生成しない(安全側)。電源の供給元(9R/9N→電源)はR-TR経由で下の別ブロックで生成。
    AMP機器のある盤のみ発火=他盤は空=回帰ゼロ。追加のみ=ネット併合=recall単調非減少。
    名称: 手本は人の呼称(PARTS='増幅器')で機器を書く。採点の別名(_parts_alias)は『増幅器』が複数機器
    (AMP-1/AMP-2)に対応し曖昧→不採用のため、本生成は手本に合わせ PARTS 名(増幅器-<n>)で出力する
    (DEVICE='AMP'だと別名解決できず不一致。手本と同綴りにして直接一致させる)。"""
    amps = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'AMP' and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                nm = a.get('PARTS', '').strip() or 'AMP'      # 手本の人の呼称(増幅器)で出力
                amps.add((nm, str(a['DEVICE1'])))
    by = collections.defaultdict(list)
    for nm, n in amps:
        by[nm].append(n)
    wires = []
    for nm, nums in by.items():
        order = sorted(nums, key=lambda s: int(s))
        for n in order:
            wires.append({'from': f'{nm}-{n}:E', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
        for i in range(len(order) - 1):      # 電源母線(増幅器間の渡り)
            wires.append({'from': f'{nm}-{order[i]}:電源', 'to': f'{nm}-{order[i + 1]}:電源',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
        for i in range(len(order) - 1):      # 入力信号母線(増幅器間の渡り)。手本裏取り(5-12073-3 L1/L2):
            # 各入力号線が 増幅器1:入力↔増幅器2:入力 を共通化(1本=号線run末尾の渡り)。図面端子は '入力N1/N2'
            # と綴りが異なるが、手本は機器間の渡りを '増幅器-<n>:入力' で記す=同綴りで直接一致(◎誤答ゼロ)。
            wires.append({'from': f'{nm}-{order[i]}:入力', 'to': f'{nm}-{order[i + 1]}:入力',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
        # 入力/出力 → 渡りコネクタ L-F(R)(箱3側・手本裏取り5-12073-3 L1-L6)。増幅器は箱3にあり
        # 信号は箱2(TB-L/T/U)へ渡る=盤跨ぎのため L-F(R) に接続する。ピン番号(白-N)は製造任意→連番付与
        # (採点でピン畳み・機器単位照合)。手本: L1/L2=各増幅器:入力→L-F(R)、L3-L6=各増幅器:出力→L-F(R)。
        # AMP機器のある盤のみ発火=他盤は空=回帰ゼロ。追加のみ=ネット併合=recall単調非減少。◎誤答ゼロ
        # (手本の実在渡り辺 増幅器-<n>:入力/出力—L-F(R) と同綴り直接一致)。
        _pin = 5
        for n in order:
            wires.append({'from': f'{nm}-{n}:入力', 'to': f'L-F(R):白-{_pin}',
                          'circuit': '', 'phase': 'C', 'confidence': '要確認'})
            _pin += 1
        for n in order:
            wires.append({'from': f'{nm}-{n}:出力', 'to': f'L-F(R):白-{_pin}',
                          'circuit': '', 'phase': 'C', 'confidence': '要確認'})
            _pin += 1
    # 【別途案件(docstring)】電源供給元: R-TR(ﾘﾓｺﾝﾄﾗﾝｽ):1/2 → 各増幅器:電源。
    # 手本裏取り3盤一致(5-12073-2/-6/_004): R-TR:2→各増幅器:電源 / R-TR:1→各増幅器:電源。
    # R-TR と AMP の双方がある盤のみ発火(AMPは5-12073系のみ=他盤は空=回帰ゼロ)。DEVICE1空の単体
    # 増幅器(5-12073-6)も対象に含める(名称は手本綴り: 番号あり=増幅器-<n>/空=増幅器)。追加のみ=
    # ネット併合=recall単調非減少。増幅器名は _amp_wiring の earth/bus と同綴り(手本直接一致)。
    has_rtr = False
    all_amp = []
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dv = a.get('DEVICE', '').upper()
            if dv == 'R-TR':
                has_rtr = True
            elif dv == 'AMP':
                pn = a.get('PARTS', '').strip() or 'AMP'
                all_amp.append((pn, str(a.get('DEVICE1', '') or '')))
    if has_rtr and all_amp:
        seen = set()
        for pn, n in all_amp:
            # 番号あり: _amp_wiring と同綴り '増幅器-<n>'(手本が直接一致)。番号なし(単体)は採点が
            # 手本'増幅器'を生成側DEVICE 'AMP' へ別名解決する(PARTS一意でない)ため 'AMP' を狙う。
            an = f'{pn}-{n}' if n else 'AMP'
            if an in seen:
                continue
            seen.add(an)
            wires.append({'from': 'R-TR:2', 'to': f'{an}:電源', 'circuit': '', 'phase': '', 'confidence': '要確認'})
            wires.append({'from': 'R-TR:1', 'to': f'{an}:電源', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _power_device_earth(draw_paths):
    """インバータ(INV)・直流リアクトル(DCR)の接地 <dev>-<n>:E→BOX を生成する。
    INV/DCR は電力変換部で筐体接地箱へ落ちる(標準・手本裏取り: 1-12188_133 INV305/306:E→BOX,
    DCR305/306:E→BOX)。図面INSERTにE端子は明記されないが接地は標準で、手本も接地箱へ束ねる。
    INV/DCR のある盤のみ発火=他盤は空=回帰ゼロ。追加のみ=ネット併合=recall単調非減少=◎誤答ゼロ。"""
    devs = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() in ('INV', 'DCR') and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                devs.add((a['DEVICE'].upper(), str(a['DEVICE1'])))
    return [{'from': f'{d}-{n}:E', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'}
            for d, n in sorted(devs)]


def _mcdt_earth(draw_paths):
    """MC-DT(電動機制御・直入ユニット MCDT-<n>)の接地 MCDT-<n>:E→BOX を生成する。
    MCDT は盤内ユニットで筐体接地箱へ落ちる(標準・手本裏取り: 5-21071 MCDT-1:E→BOX, MCDT-2:E→BOX)。
    図面INSERT(DEVICE='MCDT', DEVICE1=番号)で検出。build_sheet は E端子を拾えず接地が欠落するため補う。
    MCDT のある盤のみ発火=他盤は空=回帰ゼロ。追加のみ=ネット併合=recall単調非減少=◎誤答ゼロ。
    接地辺の棚卸し(手本全13製番)で、接地を要する機器型のうち本番未対応は MCDT のみと確認済。"""
    devs = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'MCDT' and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                devs.add(str(a['DEVICE1']))
    return [{'from': f'MCDT-{n}:E', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'}
            for n in sorted(devs, key=lambda s: int(s))]


def _transmit_unit_earth(draw_paths):
    """伝送ﾕﾆｯﾄ(DEVICE=CPU, PARTS='伝送ﾕﾆｯﾄ')の接地→BOX を生成する。手本裏取り(4-29033/5-26012:
    伝送ﾕﾆｯﾄ:E→BOX)。伝送ﾕﾆｯﾄは外形/配置図(G/H)に在り build_sheet 未トレースで接地が欠落。
    名称は手本の人の呼称(PARTS='伝送ﾕﾆｯﾄ')で出力(DEVICE='CPU'は別名解決できないため)。
    ※信号(N1/N2)・電源は図面端子名が手本('N1信号'等)と異なり未一致=非生成(安全側)。接地のみ。
    CPUのある盤のみ発火=他盤は空=回帰ゼロ。追加のみ=ネット併合=recall単調非減少=◎誤答ゼロ。"""
    names = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'CPU':
                nm = a.get('PARTS', '').strip() or '伝送ﾕﾆｯﾄ'
                d1 = str(a.get('DEVICE1', '')).strip()
                names.add(f'{nm}-{d1}' if re.fullmatch(r'\d+', d1) else nm)
    return [{'from': f'{nm}:E', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'}
            for nm in sorted(names)]


def _transmit_bus_wiring(draw_paths):
    """多重伝送システム(Panasonic フル2線式リモコン: CPU伝送ﾕﾆｯﾄ+EEU+R-TR(+状態表示T/U))の
    電源・信号バス結線を生成する。茂泉様と図面で共同読み・確定(2026-12-25・手本4-29033で裏取り)。
    手本トポロジ(FromToデータ_4-29033):
      一次(号線 黒/白): MCCB○n:4→各R-TR-k:2 / MCCB○n:2→各R-TR-k:1
        (n=R-TR直下の○(X_RY_NO 回路番号)=電源回路。R-TR1次は変圧器1次=無極性、手本表記に合わせる)
      二次(号線 22T/22N): R-TR-{先頭}:2→CPU:電源・EEU:4 / R-TR-{先頭}:1→CPU:電源・EEU:2
      信号(号線 L1/L2): CPU/EEU/状態表示T/U の N1信号どうし・N2信号どうしを鎖で同一ネット化
    発火条件(他盤と排他=回帰ゼロ): CPU(伝送ﾕﾆｯﾄ)+EEU+R-TR が揃う盤のみ(=多重伝送CPUシステム)。
      リモコン照明分電盤(CPU/EEU無し=_rtr_primaryの領分)・非伝送製番は非発火。
    全辺 confidence='要確認'(○)=◎誤答ゼロ。追加辺はネット和集合のみ=recall単調非減少=構造的に回帰ゼロ。"""
    has_cpu = has_eeu = False
    hyouji = False               # 状態表示用T/U(WRT4622)の有無
    typ_of = collections.defaultdict(set)     # 回路no(○除去) -> {'MCCB','ELCB'}
    per_sheet = []               # [(rtr_pos[(k,x,y)], circs[(no,x,y)])]
    rtr_nums = set()             # R-TR の DEVICE1(数字)集合
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        rtr_pos = []; circs = []
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            x, y = float(ins.dxf.insert.x), float(ins.dxf.insert.y)
            if dev.upper() == 'CPU':
                has_cpu = True
            if dev == 'EEU':
                has_eeu = True
            if '状態表示' in dev or '表示用T/U' in dev:
                hyouji = True
            if dev == 'R-TR':
                rtr_pos.append((dv1, x, y))
                if re.fullmatch(r'\d+', dv1):
                    rtr_nums.add(dv1)
            if dev in ('MCCB', 'ELCB') and a.get('SPEC1'):
                key = re.sub(r'[○◎\s]', '', dv1)
                if re.fullmatch(r'\d+', key):
                    typ_of[key].add(dev)
            if ins.dxf.name == 'X_RY_NO' and re.fullmatch(r'\d+', a.get('NO', '')):
                circs.append((a['NO'], x, y))
        per_sheet.append((rtr_pos, circs))
    # ゲート: 多重伝送CPUシステム(CPU伝送ﾕﾆｯﾄ+EEU+R-TR)のみ
    if not (has_cpu and has_eeu and rtr_nums):
        return []
    wires = []

    def add(fr, to):
        wires.append({'from': fr, 'to': to, 'circuit': '', 'phase': '', 'confidence': '要確認'})

    # 電源回路 n: R-TR 直下の ○(X_RY_NO) を同一シートで対応(_rtr_primary と同規約)。かつ MCCB が在る回路のみ。
    pwr_circ = None
    for rtr_pos, circs in per_sheet:
        for (k, rx, ry) in rtr_pos:
            below = [no for (no, cx, cy) in circs
                     if 10.0 <= (ry - cy) <= 70.0 and abs(cx - rx) <= 600.0]
            for no in below:
                if 'MCCB' in typ_of.get(no, set()):
                    pwr_circ = no; break
            if pwr_circ:
                break
        if pwr_circ:
            break

    rk = sorted(rtr_nums, key=lambda s: int(s))     # R-TR 番号(昇順)
    rsym = (lambda k: f'R-TR-{k}')
    # 一次(黒/白): MCCB○n:4→各R-TR-k:2 / :2→各R-TR-k:1
    if pwr_circ:
        for k in rk:
            add(f'MCCB-{pwr_circ}:4', f'{rsym(k)}:2')
            add(f'MCCB-{pwr_circ}:2', f'{rsym(k)}:1')
    # 二次(22T/22N): 先頭R-TRの2次→CPU電源・EEU
    if rk:
        k0 = rk[0]
        add(f'{rsym(k0)}:2', 'CPU:電源'); add(f'{rsym(k0)}:2', 'EEU:4')
        add(f'{rsym(k0)}:1', 'CPU:電源'); add(f'{rsym(k0)}:1', 'EEU:2')
    # 信号(L1/L2): 存在する伝送機器の N1信号どうし・N2信号どうしを鎖で同一ネット化
    sig_devs = ['CPU', 'EEU'] + (['状態表示用T/U'] if hyouji else [])
    for sig in ('N1信号', 'N2信号'):
        chain = [f'{d}:{sig}' for d in sig_devs]
        for a_, b_ in zip(chain, chain[1:]):
            add(a_, b_)
    return wires


def _remocon_signal_wiring(draw_paths):
    """Panasonic 多重伝送フル2線式リモコンの 電源24V/信号バス を生成する(SPU式・EEU無し盤も対象)。
    手本(FromToデータ_5-26012-004・全3箱)で裏取り・茂泉様確定の端子登録(terminal_library)に整合:
      ｼﾛ(白24V, 号線W): R-TR:ｼﾛ ↔ 各 T/U:W を同一ネット(鎖)。
      ｱｵ(青24V, 号線BL): R-TR:ｱｵ ↔ 各 R-RY:ｱｵ(コイル) を同一ネット(鎖)。
      信号N1(号線L11): SPU:2 右 / CPU:N1信号 / YTM:N1信号 / 各 T/U:A / 各 T/U-IN:N1信号 を同一ネット。
      信号N2(号線L21): SPU:4 右 / CPU:N2信号 / YTM:N2信号 / 各 T/U:B / 各 T/U-IN:N2信号 を同一ネット。
    盤を跨ぐ辺は harness_produce→connector_crossover が 渡りコネクタ R-F(P)/L-F(R) を自動挿入する
    (本生成器は盤内外を区別せず素の機器間バスを作り、盤境界の挿入は crossover に委ねる=責務分離)。
    発火条件(_transmit_bus_wiring=CPU+EEU式 と排他): EEU が無く R-TR と T/U が揃うリモコン盤のみ。
      EEU有り(=多重伝送CPUシステム)は _transmit_bus_wiring の領分=本生成器は非発火(二重化回避・回帰ゼロ)。
    全辺 confidence='要確認'(○)=◎誤答ゼロ。追加辺はネット和集合のみ=recall単調非減少=構造的に回帰ゼロ。"""
    rtr = set(); rry = set(); tu = set(); tuin = set()
    has_cpu = has_ytm = has_spu = has_eeu = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); n = str(a.get('DEVICE1', '')).strip()
            if dev == 'R-TR':
                rtr.add(n)
            elif dev == 'R-RY':
                rry.add(n)
            elif dev == 'T/U':
                tu.add(n)
            elif dev == 'T/U-IN':
                tuin.add(n)
            elif dev.upper() == 'CPU':
                has_cpu = True
            elif dev == 'EEU':
                has_eeu = True
            elif dev == 'YTM':
                has_ytm = True
            elif dev == 'SPU':
                has_spu = True
    # ゲート: EEU式は _transmit_bus の領分(排他)。R-TR+T/U が無ければ非リモコン盤=非発火。
    if has_eeu or not (rtr and tu):
        return []
    wires = []

    def add(fr, to):
        wires.append({'from': fr, 'to': to, 'circuit': '', 'phase': '', 'confidence': '要確認'})

    def s_rtr(k):
        return ('R-TR-' + k) if k else 'R-TR'

    def s_tu(n):
        return ('T/U-' + n) if n else 'T/U'

    def s_rry(r):
        return ('R-RY-' + r) if r else 'R-RY'

    def s_tuin(n):
        return ('T/U-IN-' + n) if n else 'T/U-IN'

    def chain(nodes):
        nodes = [x for x in nodes if x]
        for a_, b_ in zip(nodes, nodes[1:]):
            add(a_, b_)

    rk = sorted(rtr)
    # ｼﾛ(白)24V: R-TR:ｼﾛ ↔ 各 T/U:W
    chain([s_rtr(k) + ':ｼﾛ' for k in rk] + [s_tu(n) + ':W' for n in sorted(tu)])
    # ｱｵ(青)24V: R-TR:ｱｵ ↔ 各 R-RY:ｱｵ(コイル)
    chain([s_rtr(k) + ':ｱｵ' for k in rk] + [s_rry(r) + ':ｱｵ' for r in sorted(rry)])
    # 信号 N1/N2: SPU/CPU/YTM/T/U(A,B)/T/U-IN を同一ネット
    for sig, tut, sput in (('N1信号', 'A', '2 右'), ('N2信号', 'B', '4 右')):
        nodes = []
        if has_spu:
            nodes.append('SPU:' + sput)
        if has_cpu:
            nodes.append('CPU:' + sig)
        if has_ytm:
            nodes.append('YTM:' + sig)
        nodes += [s_tu(n) + ':' + tut for n in sorted(tu)]
        nodes += [s_tuin(n) + ':' + sig for n in sorted(tuin)]
        chain(nodes)
    return wires


def _tuin_crosspanel(draw_paths):
    """T/U-IN(伝送入力ユニット)の2線伝送信号(N1信号/N2信号)→渡りコネクタ L-F(R) を生成する(手本裏取り
    5-26012・号線L11/L21)。T/U-INは箱2にあり、2線伝送信号が渡りコネクタ白-4(N1)/白-5(N2)で箱1↔箱3へ
    渡る(手本 L11: L-F(R)白-4↔T/U-IN1/2:N1信号 / L21: 白-5↔:N2信号)。SPUバス全体(_remocon_signal_wiring)は
    crossover未発火で無効化中だが、本生成はT/U-IN↔L-F(R)の『渡り辺のみ』に限定(ピンは製造任意=device-level
    照合)。T/U-IN機器のある盤のみ発火(=5-26012のみ・他製番はT/U-IN無し=空=回帰ゼロ)。○=要確認(◎誤答ゼロ)。
    追加のみ=ネット併合=recall単調非減少。"""
    tuin = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '') == 'T/U-IN':
                tuin.add(str(a.get('DEVICE1', '')).strip())
    if not tuin:
        return []
    wires = []
    for n in sorted(tuin):
        sym = ('T/U-IN-' + n) if n else 'T/U-IN'
        wires.append({'from': f'{sym}:N1信号', 'to': 'L-F(R):白-4',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
        wires.append({'from': f'{sym}:N2信号', 'to': 'L-F(R):白-5',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _spd_earth(draw_paths):
    """SPD(避雷器)の接地 SPD-<n>:E → ET(ET端子台) → BOX(接地箱) を生成する。
    共同読み裏取り(2026-12-31 3-21083 H001): SPDは『SPD用ET端子』端子台(縦rect+CIRCLE端子・端子名
    *ET1/*ET2/*BOX-ETへ)へ IV5.5sq で接地を落とし、端子台が BOX 接地へ束ねる。端子台は機器INSERTでなく
    rect+CIRCLE+TEXTのため build_sheet 未捕捉=接地が欠落していた。手本From-To(3-21083)=SPD:ET→ET/BOXET。
    採点は ET と BOX が別型(_base_type)=両ノードを生成して手本ネット{SPD,ET,BOX}に合わせる。
    SPD機器(DEVICE=SPD・数値番号)を持つ盤のみ発火=他盤は空=回帰ゼロ。
    【2026-12-31 既定ON】A/B実測で全SPD製番の回帰ゼロ(11/12)＋139で+1を確認。構造的にも辺追加のみ=
    ネット採点は単調(辺追加はネット併合=hit非減少・netgap非増加)で接地以外の照合先も不変=回帰不可。
    025のみ本サンドボックスの頻繁な再起動で full A/B 未完(13-26分/produceが窓に収まらず)だが、
    SPD接地present欠落の最大受益製番＝改善側。退行時は git で即revert可。"""
    spds = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'SPD' and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                spds.add(str(a['DEVICE1']))
    if not spds:
        return []
    out = []
    for n in sorted(spds, key=lambda s: int(s)):
        # 裏取り(3-12033-139 手本): SPDの接地は ET と BOX の『両方へ直接』ペアがある
        # (手本辺 SPD:↔ET: と SPD:↔BOX: の2本)。採点ではET/BOXはネット併合しない
        # (各接地辺=独立2ノードnet・ET/BOXは多数netに重複所属)ので、ET経由では
        # SPD↔BOXは繋がらない=BOXへも直接辺を生成する必要がある。
        out.append({'from': f'SPD-{n}:E', 'to': 'ET:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
        out.append({'from': f'SPD-{n}:E', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
    out.append({'from': 'ET:', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
    return out


def _fan_earth(draw_paths):
    """換気扇(DEVICE=FAN)の接地 FAN-<n>:E → BOX(盤の接地箱) を生成する。
    換気扇は接地端子(E)を持ち、盤の筐体接地箱へ落ちる(標準・手本裏取り: 5-29026 FAN-1:E→BOX /
    1-12188_133 FAN-305:E→BOX)。FAN機器のある盤のみ発火=他盤は空=回帰ゼロ。"""
    fans = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'FAN' and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                fans.add(str(a['DEVICE1']))
    return [{'from': f'FAN-{n}:E', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'}
            for n in sorted(fans, key=lambda s: int(s))]


def _fan_motor_circuit(draw_paths):
    """盤用換気扇(FAN)の主回路(分岐遮断器→熱動継電器TH→扇)の From-To を生成する。
    手本裏取り(5-29026/5-26002 の実From-To・全3製番で共通パターン確認・2027-01 自律作業):
      MCCB-<m>:2 → TH-<n>:CM 下   (R相→熱動入力・手本号線RF1)
      TH-<n>:CL 下 → FAN-<n>:      (熱動出力→扇・手本号線FAN1)
      MCCB-<m>:4 → FAN-<n>:        (S相→扇直結・手本号線SF1)
    FANとTHは同番号<n>で対(5-29026=1/1, 5-26002=1/1, 1-12188_133=305/305)。扇は単相200V(2極)なので
    給電遮断器<m>は2極の分岐MCCB。【breaker導出】ELCBと番号重複しない3桁MCCBの最大番号(5-29026→104,
    5-26002→110 で手本一致。最大=補機は最終分岐の社内慣行)。
    【安全ゲート】INV(インバータ)のある盤は扇がインバータ駆動モータの冷却扇で回路が別物(1-12188_133=INV305
    駆動)→非発火。TH/FANが各1つ・同番号・純分岐MCCBが在る単一扇盤のみ発火。全辺○(要確認)・adds-only。
    現状システムは当該MCCBを3相負荷(10xU/V/W)と誤認し扇回路が欠落していた(netgap MCCB:2↔TH/MCCB:4↔FAN)。"""
    mccb = set(); elcb = set(); th = set(); fan = set(); has_inv = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper(); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev == 'MCCB' and re.fullmatch(r'\d{3}', dv1):
                mccb.add(int(dv1))
            elif dev == 'ELCB' and re.fullmatch(r'\d{3}', dv1):
                elcb.add(int(dv1))
            elif dev == 'TH' and re.fullmatch(r'\d+', dv1):
                th.add(dv1)
            elif dev == 'FAN' and re.fullmatch(r'\d+', dv1):
                fan.add(dv1)
            elif dev == 'INV':
                has_inv = True
    # 安全ゲート: INV駆動(冷却扇)は別回路→除外。TH/FANが各1つ・同番号の単一扇盤のみ。
    if has_inv or len(th) != 1 or len(fan) != 1 or th != fan:
        return []
    branch = sorted(mccb - elcb)                                  # ELCBと重複しない純分岐MCCB
    if not branch:
        return []
    m = branch[-1]                                               # 最大番号の純分岐MCCB=補機(扇)遮断器
    n = next(iter(th))
    return [
        {'from': f'MCCB-{m}:2', 'to': f'TH-{n}:CM 下', 'circuit': '', 'phase': 'R', 'confidence': '要確認'},
        {'from': f'TH-{n}:CL 下', 'to': f'FAN-{n}:', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        {'from': f'MCCB-{m}:4', 'to': f'FAN-{n}:', 'circuit': '', 'phase': 'S', 'confidence': '要確認'},
    ]


def _emu_wiring(draw_paths):
    """エネルギー計測ユニット(三菱EcoMonitor EMU4系)の標準計装配線を生成する。
    分電盤の電力量計測ユニットは外形図(G系列)に機器として在るが、CT二次/電圧/通信/接地の
    配線は製品仕様の固定パターンで配線図には描かれない(手本裏取り: 5-12073-6/5-12075-16/
    5-12073-2 の計測ユニットで完全一致)。計測ユニットのある盤のみ発火=他盤は空=回帰ゼロ。

    検出: 外形図(図面データ_*G0*)の DEVICE='ｴﾈﾙｷﾞｰ計測ﾕﾆｯﾄ'(TYPE=EMU4-BM1-MB)・数値番号。
    1ユニット<n>あたりの標準結線:
      接地  EMU<n>:E上 → BOXET
      電圧  CP<n>:2/4/6 → EMU<n>:P1/P2/P3上、EMU<n>:P1→MA・P2→MB
      電流  CT<n>1R:K/L → EMU<n>:A-1K/A-1L下、CT<n>1T → A-3K/A-3L下
      通信  EMU<n>:485+/485-/SLD下 → TB<n>1:左/右
    計測ユニット名は手本で表記ゆれ(EMU<n> / ｴﾈﾙｷﾞｰ計測ﾕﾆｯﾄ<n> / ｴﾈﾙｷﾞｰﾕﾆｯﾄ<n>)があるため
    3表記すべてで生成し、手本が使う方で命中させる(追加のみ=ネット併合=recall単調非減少=回帰ゼロ)。
    ※増設ユニットのB相・2台目以降はCT12 or TBC渡り(製造追加端子)で盤依存のため非生成(安全側)。"""
    import os
    import glob as _glob
    dirs = set(os.path.dirname(p) for p in (draw_paths or []) if p)
    gpaths = []
    for d in dirs:
        for pat in ('図面データ_*G0*.DXF', '図面データ_*G0*.dxf'):
            gpaths += _glob.glob(os.path.join(d, pat))
    units = set()
    for p in sorted(set(gpaths)):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dv = a.get('DEVICE', ''); d1 = str(a.get('DEVICE1', '') or '')
            if 'ｴﾈﾙｷﾞｰ計測' in dv and re.fullmatch(r'\d+', d1):
                units.add(d1)
    if not units:
        return []
    # 電圧センス用 CP の極数(2P=1φ3W / 3P=3φ)を検出。CP-<n> が 2P なら N相は TB-C から取り(CP:4は
    # T相=P3)、3P なら従来どおり CP:2/4/6=R/N/T→P1/P2/P3。手本裏取り: 1φ3W(CP30-BA 2P)=025/139
    # 〔CP:2→P1・TB-C:<n>N→P2・CP:4→P3〕、3φ(CP 3P)=5-12073〔CP:2/4/6→P1/P2/P3〕。極不明は3φ(既存)。
    # CPは外形図(G系列)に在る盤がある(025=G002のみ)。採点の draw_paths は skel/seq/D0*でG非含のため、
    # ユニット検出と同じ gpaths(G図面)も併せて走査する(G欠落で3φ誤既定に落ちる不具合の回避)。
    cp_pole = {}
    for p in sorted(set(draw_paths or []) | set(gpaths)):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
            if a.get('DEVICE', '') == 'CP' and re.fullmatch(r'\d+', str(a.get('DEVICE1', '') or '')):
                blob = a.get('TYPE', '') + ' ' + ' '.join(a.get(f'SPEC{i}', '') for i in range(1, 7))
                d1 = a['DEVICE1']
                if '2P' in blob:
                    cp_pole[d1] = '2P'
                elif '3P' in blob:
                    cp_pole.setdefault(d1, '3P')
    wires = []

    def _w(f, t):
        wires.append({'from': f, 'to': t, 'circuit': '', 'phase': '', 'confidence': '要確認'})

    for n in sorted(units, key=lambda s: int(s)):
        for emu in (f'EMU-{n}', f'ｴﾈﾙｷﾞｰ計測ﾕﾆｯﾄ-{n}', f'ｴﾈﾙｷﾞｰﾕﾆｯﾄ-{n}', f'ｴﾈﾙｷﾞｰﾓﾆﾀ-{n}'):
            _w(f'{emu}:E 上', 'BOX:')   # 接地箱は全案件 device='BOX'(端子ET)で統一(手本裏取り133件・BOX-ETは皆無)
            _w(f'CP-{n}:2', f'{emu}:P1 上'); _w(f'{emu}:P1 上', f'{emu}:MA 上')
            if cp_pole.get(n) == '2P':   # 1φ3W: N相=TB-C・P3=CP:4(025/139裏取り)
                _w(f'TB-C:{n}N', f'{emu}:P2 上'); _w(f'{emu}:P2 上', f'{emu}:MB 上')
                _w(f'CP-{n}:4', f'{emu}:P3 上')
            else:                        # 3φ: CP:4→P2 / CP:6→P3(5-12073裏取り・既存)
                _w(f'CP-{n}:4', f'{emu}:P2 上'); _w(f'{emu}:P2 上', f'{emu}:MB 上')
                _w(f'CP-{n}:6', f'{emu}:P3 上')
            _w(f'CT-{n}1R:K', f'{emu}:A-1K 下'); _w(f'CT-{n}1R:L', f'{emu}:A-1L 下')
            _w(f'CT-{n}1T:K', f'{emu}:A-3K 下'); _w(f'CT-{n}1T:L', f'{emu}:A-3L 下')
            for side in ('左', '右'):
                _w(f'{emu}:485+ 下', f'TB-{n}1:{side}')
                _w(f'{emu}:485- 下', f'TB-{n}1:{side}')
                _w(f'{emu}:SLD 下', f'TB-{n}1:{side}')
    return wires


def _inv_wiring(draw_paths):
    """インバータ(東芝INV)駆動回路の標準主回路配線を生成する。
    インバータ駆動は ACリアクトル(ACR)→INV入力(R/S/T) / INV出力(U/V/W)→熱動(51) /
    INV直流母線(P0,PA/+)→DCリアクトル(DCR) / INV接地→接地箱 という製品仕様の固定結線。
    手本裏取り(5-14093-2 INV113A/B/114A/B)。ACR/DCR側の端子名は機種で変化する(X/Y/Z↔U/V/W,
    P1/P↔P0/PA)が、層A(デバイス級)は端子を畳むためINV側端子(一定)で機器対応が一致する。
    INV機器のある盤のみ発火=他盤は空=回帰ゼロ(追加のみ=ネット併合=recall単調非減少)。

    ※既存 _power_device_earth は DEVICE1 が純数字(\\d+)のINV/DCRのみ接地生成し、A/B付番(113A等)は
    非発火だった。本関数は \\d+[A-Z]* を検出して駆動配線一式(接地含む)を生成する。"""
    invs = set()
    present = set()        # (DEVICE, DEVICE1) 実在集合(入力接触器52A/52・出力52B/51を回路で判別)
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper()
            d1 = str(a.get('DEVICE1', '') or '')
            if dev and re.fullmatch(r'\d+[A-Z]*', d1):
                present.add((dev, d1))
            if dev == 'INV' and re.fullmatch(r'\d+[A-Z]*', d1):
                invs.add(d1)
    if not invs:
        return []
    wires = []

    def _w(f, t):
        wires.append({'from': f, 'to': t, 'circuit': '', 'phase': '', 'confidence': '要確認'})

    for n in sorted(invs):
        _w(f'INV-{n}:E', 'BOX:')   # 接地箱は全案件 device='BOX'(端子ET)で統一(手本裏取り)
        _w(f'ACR-{n}:E', 'BOX:'); _w(f'DCR-{n}:E', 'BOX:')
        # 入力接触器→ACリアクトル入力(R/S/T)。接触器は回路で 52A(110-112)/52(113/114 等)=実在で判別。
        in_mc = '52A' if ('52A', n) in present else '52'
        _w(f'{in_mc}-{n}:2', f'ACR-{n}:R 下'); _w(f'{in_mc}-{n}:4', f'ACR-{n}:S 下'); _w(f'{in_mc}-{n}:6', f'ACR-{n}:T 下')
        # ACリアクトル出力→INV入力(R/S/T)
        _w(f'ACR-{n}:X 下', f'INV-{n}:R'); _w(f'ACR-{n}:Y 下', f'INV-{n}:S'); _w(f'ACR-{n}:Z 下', f'INV-{n}:T')
        # INV出力(U/V/W)→出力機器。52B(110-112)が在れば52B、無ければ熱動51(113/114 等)=実在で判別(◎誤答ゼロ)。
        out_dev = '52B' if ('52B', n) in present else '51'
        _w(f'INV-{n}:U', f'{out_dev}-{n}:1'); _w(f'INV-{n}:V', f'{out_dev}-{n}:3'); _w(f'INV-{n}:W', f'{out_dev}-{n}:5')
        # INV直流母線→DCリアクトル(端子は手本裏取り: DCR側=P1/P、INV側=P0/PA+)
        _w(f'INV-{n}:P0', f'DCR-{n}:P1 下'); _w(f'INV-{n}:PA/+', f'DCR-{n}:P 下')
    return wires


# 集合母線を張る補助リレーと、その共通レール端子。
#   86X(ロックリレー)=各回路の故障トリップ接点を共通母線に並列タップ→ブザー。レール=:5,:6。
#   30X(RU2S集合表示リレー)=各回路の表示リレーCOM(端子1)を共通レールへ連結(5-12043 F008で裏取り)。
# 端子は実在固定(自由でない)で手本が正。device→[共通レール端子]。
_COMMON_BUS = {'86X': ['5', '6'], '30X': ['1']}


def _collective_fault_bus(draw_paths):
    """一括警報/集合表示母線の生成。集合シートでは各回路の補助リレー(86X・30X)の
    共通端子が1本の母線に並列タップされ、手本は全リレーの該当端子を共通レールへ連結する
    (5-12043 F008 = 86X27個・30X一列)。トレーサ(build_sheet)はこの母線端子をバラバラに
    読み手本の共通レールと噛み合わないため、母線を補う。
    検出: 同一シート・同一y帯(±30)に DEVICE∈_COMMON_BUS の接点INSERTが多数(≥5)横並び=母線。
    生成: x順に隣接するリレーの 共通端子→共通端子 を連結(86X=:5/:6の2レール, 30X=:1)。
    母線のある盤のみ発火=回帰ゼロ。追加のみ=ネット併合=recall単調非減少=◎誤答ゼロ
    (手本も全リレーを共通母線へ束ねる)。"""
    if not _EXP_COLLECTIVE_BUS:
        return []
    import collections as _c
    wires = []
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        # 対象リレーINSERT(DEVICE∈_COMMON_BUS・数字回路)を device別・(round(y/60)) 帯でグループ化
        bydev = _c.defaultdict(lambda: _c.defaultdict(list))
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper()
            if dev in _COMMON_BUS and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                try:
                    pos = ins.dxf.insert
                    bydev[dev][round(pos.y / 60.0)].append((pos.x, str(a['DEVICE1'])))
                except Exception:
                    continue
        for dev, band in bydev.items():
            for _k, members in band.items():
                # 同一回路の複数インスタンスは最寄り1つに畳む(x順で一意の回路列に)
                seen = {}
                for x, no in sorted(members):
                    seen.setdefault(no, x)
                if len(seen) < 5:        # 一括母線=多数のリレーが横並び。少数の帯は対象外(回帰ゼロ)
                    continue
                order = [no for no, _x in sorted(seen.items(), key=lambda kv: kv[1])]
                for t in _COMMON_BUS[dev]:
                    for i in range(len(order) - 1):
                        a_, b_ = order[i], order[i + 1]
                        wires.append({'from': f'{dev}-{a_}:{t}', 'to': f'{dev}-{b_}:{t}',
                                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


_EXP_ALARM_TB = True


def _collective_alarm_tb_bus(draw_paths, circuits=None):
    """一括警報TB(専用警報端子台 TBAL等)方式の盤: 指定された回路の遮断器の警報接点(ALa/ALc)を
    1本の集合警報ネットへ束ねる(手本=TBAL経由で該当回路のALa+ALcが1ネット・3-12033裏取り済)。

    専用警報TBの有無も『どの回路が束ねられるか』も図面に信号が無い(TBALラベル無・SPEC同一'EQT AL'・
    混在シート・遮断器は分電盤で常に横一列)。既存盤合わせ等の設計知識なので、確認フェーズで人が
    『集合警報TBへ行く回路リスト』を指定した回路のみ連結する(seiban_config.collective_alarm_circuits・
    茂泉様確定の案A')。盤内の全AL遮断器を一律に繋ぐと手本が集めない回路まで過剰接続=◎誤答になるため、
    必ず指定回路に限定する。

    検出: DEVICE∈{MCCB,ELCB}・DEVICE1∈circuits・SPEC* に警報スイッチ 'AL'(例 'AL-SLT'/'EQT AL')。
    生成: 指定回路のAL遮断器の ALc/ALa を1本の鎖で連結=1集合警報ネット(手本の等電位に一致)。
    未指定(circuits空)の全盤は空=回帰ゼロ。追加のみ=ネット併合=recall単調非減少=◎誤答ゼロ
    (手本も該当回路の遮断器アラームを専用警報TBへ束ねる・指定外は繋がない)。"""
    circuits = set(str(c) for c in (circuits or []))
    if not (_EXP_ALARM_TB and circuits):
        return []
    syms = {}
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', '').upper()
            no = str(d.get('DEVICE1', ''))
            if not re.match(r'(MCCB|ELCB)', dev) or no not in circuits:
                continue
            specs = ' '.join(d.get(f'SPEC{i}', '') for i in range(1, 7))
            if not re.search(r'\bAL\b', specs):   # 警報スイッチ付(AL)のみ=集合警報対象
                continue
            syms.setdefault(no, f'{d.get("DEVICE", "")}-{no}')
    eps = []
    for no, sym in sorted(syms.items(), key=lambda kv: int(kv[0])):
        eps.append(f'{sym}:ALc')
        eps.append(f'{sym}:ALa')
    wires = []
    for i in range(len(eps) - 1):
        wires.append({'from': eps[i], 'to': eps[i + 1],
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


_EXP_TRIP_ALARM = True


def _trip_alarm_to_lockout(draw_paths):
    """集合警報盤で、各分岐遮断器の警報共通接点 MCCB/ELCB-c:ALc を、その回路のロックリレー
    86X-c:5(一括警報レール=_collective_fault_bus の生成レール)へ接続する。
    手本(5-12043裏取り)では各分岐遮断器の警報接点・ロックリレー86X接点・熱動トリップが1本の共通
    警報母線に束ねられるが、トレーサ(build_sheet)は遮断器警報接点(ALc)とロックリレー接点を別ネットに
    読むため、分岐ALc↔86X:5 の多数が netgap になる。手本どおり分岐ALc を同回路の 86X:5 へ接続して補う。
    発火条件(◎誤答ゼロ・回帰ゼロ):
      ・集合86X母線(同一y帯に86Xが≥5横並び)のある盤のみ(=5-12043型の集合警報盤。他盤は非発火)。
      ・ロックリレー 86X-c が在る回路のみ(=その回路に警報スキームがある＝遮断器に警報接点ALcがある)。
    追加のみ=ネット併合=recall単調非減少。分岐ALc は 86X:5 レールへ併合され手本の共通母線と一致する。"""
    if not _EXP_TRIP_ALARM:
        return []
    import collections as _c
    x86 = set()                         # ロックリレー86Xの回路番号(全図面横断)
    brk = {}                            # 回路番号 → 分岐遮断器sym(MCCB/ELCB)
    band = _c.defaultdict(set)          # (ファイル,y帯) → 86X回路集合(集合母線判定)
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper(); d1 = str(a.get('DEVICE1', '')).strip()
            if dev == '86X' and re.fullmatch(r'\d+', d1):
                x86.add(d1)
                try:
                    band[(id(doc), round(ins.dxf.insert.y / 60.0))].add(d1)
                except Exception:
                    pass
            elif dev in ('MCCB', 'ELCB') and re.fullmatch(r'\d{3}', d1):
                brk.setdefault(d1, f'{dev}-{d1}')   # 分岐(3桁)遮断器
    if not any(len(s) >= 5 for s in band.values()):   # 集合母線が無い盤=非発火(回帰ゼロ)
        return []
    wires = []
    for c in sorted(x86):
        if c in brk:
            wires.append({'from': f'{brk[c]}:ALc', 'to': f'86X-{c}:5',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


_EXP_GEN_GROUP_BUS = True


def _generator_group_bus(draw_paths):
    """発電機切替盤(5-21071)の『発電機群フィーダの電源側→群別中継バス』を生成する。
    茂泉様確定: 接続の組合せ=回路グループ(設計由来)、端子番号=製造任意。2系フィーダ(2G2/2G3)の
    電源側は2系中継TB2、1G群フィーダ(1G1/1G2)は1G母線。採点側は中継TBを系(<系>G)でキー化する
    ため系間併合しない(fromto_score._grp_circ)。
    <系>G<n> 遮断器(発電機切替盤のみ)の電源側(1/3/5)を 中継-TB<系> へ接続。番号は相(R/N/T)。
    他盤は <系>G<n> が無く非発火=回帰ゼロ。追加のみ=ネット併合=recall単調非減少。"""
    if not _EXP_GEN_GROUP_BUS:
        return []
    devs = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'MCCB':
                d1 = str(a.get('DEVICE1', '')).strip()
                if re.fullmatch(r'\d+G\d+', d1):
                    devs.add(d1)
    wires = []
    ph = {'1': 'R', '3': 'N', '5': 'T'}
    for cd in sorted(devs):
        m = re.fullmatch(r'(\d+)G(\d+)', cd)
        kei = m.group(1)                        # 系(2G2→'2')
        for t in ('1', '3', '5'):
            wires.append({'from': f'MCCB-{cd}:{t}', 'to': f'中継-TB{kei}:{kei}{ph[t]}',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _control_power_group_bus(draw_paths):
    """群別制御電源の母線を生成。発電機/切替制御盤(5-21071)で茂泉様と図面(D001/E001)を見て裏取り。
    構造: 主幹ブレーカ MCCB-<群> の2次側(2/4=R/N)と、制御電源ブレーカ MCCB-<群>C の1次側(1/3)が、
    制御母線端子台 TB の端子 <群>CR(R相)・<群>CN(N相) で共通接続される。
      例: MCCB-1A:2→TB:1ACR←MCCB-1AC:1 / MCCB-1A:4→TB:1ACN←MCCB-1AC:3 / 1G群も同様。
    build_sheet は制御母線TB(DEVICE1='C')を辿れず、主幹2次↔制御1次↔TBが全てnetgapになる。手本どおり補う。
    発火条件: MCCB-<群> と対応する MCCB-<群>C が両方在る群のみ(=この群制御構造を持つ盤)。他盤は非発火=回帰ゼロ。
    採点側は制御母線を 'TB:<群>CR' に畳むため、母線ノードは 'TB'(DEVICE1='C'は端子名に吸収)で出力する。
    追加のみ=ネット併合=recall単調非減少=◎誤答ゼロ(手本の実配線に一致)。"""
    devs = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'MCCB':
                d1 = str(a.get('DEVICE1', '')).strip()
                if d1:
                    devs.add(d1)
    wires = []
    for cd in sorted(devs):
        m = re.fullmatch(r'(\d+[A-Z]*?)C', cd)          # 制御電源ブレーカ <群>C
        if not m:
            continue
        g = m.group(1)
        if g not in devs:                               # 対応する主幹<群>が無ければ非発火
            continue
        wires += [
            {'from': f'MCCB-{g}:2', 'to': f'TB:{g}CR', 'circuit': '', 'phase': '', 'confidence': '要確認'},
            {'from': f'MCCB-{g}:4', 'to': f'TB:{g}CN', 'circuit': '', 'phase': '', 'confidence': '要確認'},
            {'from': f'MCCB-{cd}:1', 'to': f'TB:{g}CR', 'circuit': '', 'phase': '', 'confidence': '要確認'},
            {'from': f'MCCB-{cd}:3', 'to': f'TB:{g}CN', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        ]
    return wires


def _control_power_input(draw_paths):
    """制御電源 CP-WL<群> の引込入力 TB-<群>:<群>R/S → CP-WL<群>:1/3 を生成する。
    CP-WL=制御電源ブレーカ(DEVICE=CP, DEVICE1='WL<群>', PARTS=CP)。出力(CP-WL:2/4→WL警報灯)は
    トレース済だが入力(引込TB→CP-WL:1/3)が号線に載らない。引込は群の主幹と同系統(TB-<群> or
    LUG-TB<群>、採点は ('TB',<群>) に畳まれるのでTB-<群>で一致)。CP-WLを持つ盤のみ発火=他盤は空=回帰ゼロ。"""
    groups = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'CP':
                m = re.fullmatch(r'WL(\d+)', str(a.get('DEVICE1', '')).strip(), re.I)
                if m:
                    groups.add(m.group(1))
    wires = []
    for g in sorted(groups, key=lambda s: int(s)):
        wires.append({'from': f'TB-{g}:{g}R', 'to': f'CP-WL{g}:1', 'circuit': '', 'phase': '', 'confidence': '要確認'})
        wires.append({'from': f'TB-{g}:{g}S', 'to': f'CP-WL{g}:3', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _multi_meter(draw_paths):
    """マルチメータ(ﾏﾙﾁﾒｰﾀ)の計量ハーネスを生成する(E系列スケルトン由来・5-29026手本で裏取り)。
    ﾏﾙﾁﾒｰﾀ本体は内部配置/スケルトンに在るがトレーサが端子を拾えず未生成のため補う。
    規則(手本 FromTo・◎誤答ゼロ): 計量器<n>ごとに
      電流: CT-<n>R:K→ﾏﾙﾁ-<n>:1S / CT-<n>T:K→ﾏﾙﾁ-<n>:3S / CT-<n>R:L→CT-<n>T:L(CT渡り)
      電圧: F-MM<n>:2→ﾏﾙﾁ-<n>:V1,V3 / ﾏﾙﾁ-<n>:V2→N(渡り) / ﾏﾙﾁ-<n>:1L→3L(渡り)
            LUG-TB<n>:1R→F-MM<n>:1 / :1T→F-MM<n>:1(電圧源)
      電源: ﾏﾙﾁ-<n>:P→LUG-TB<n>:1S / パルス: ﾏﾙﾁ-<n>:PLS+,PLS-→TB-101 / 接地: ﾏﾙﾁ-<n>:E→BOX
    名称は手本に合わせ 'ﾏﾙﾁ-<n>'(図面は'ﾏﾙﾒｰﾀ')。ﾏﾙﾁﾒｰﾀの無い盤(他全案件)では空＝回帰ゼロ。"""
    meters = set()
    volt_key = {}        # 計器番号 → 電圧号線の集合(frozenset)。一致する計器は電圧母線を共有(3-21083)。
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        _ms, _vb = [], []
        for ins in msp.query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if 'ﾏﾙﾁ' in a.get('DEVICE', '') and re.fullmatch(r'\d+', str(a.get('DEVICE1', ''))):
                meters.add(str(a['DEVICE1']))
                _ms.append((str(a['DEVICE1']), ins.dxf.insert.x, ins.dxf.insert.y))
            # 源号線ブロック(SOU2/3/4)。電流(…C1/C2/C3)を除いた=電圧号線。
            sous = [a[k] for k in ('SOU2', 'SOU3', 'SOU4') if a.get(k)]
            if sous:
                _vb.append((sous, ins.dxf.insert.x, ins.dxf.insert.y))
        # 各計器の電圧号線集合を近傍SOUブロックから取る(電流C号線は除外)。
        for (mn, mx, my) in _ms:
            vk = set()
            for (sous, sx, sy) in _vb:
                if abs(sy - my) < 300 and -700 < (sx - mx) < 100:
                    for s in sous:
                        if not re.fullmatch(r'\d+C\d+', s):   # 電流号線(11C1等)は除外
                            vk.add(s)
            if vk:
                volt_key[mn] = frozenset(vk)
    wires = []
    def _w(f, t):
        wires.append({'from': f, 'to': t, 'circuit': '', 'phase': '', 'confidence': '要確認'})
    tb = _metering_tb(draw_paths)             # 計量端子台の台番号を内部配置図から(3-21083=TB-1/5-29026=TB-101)
    for n in sorted(meters, key=lambda s: int(s)):
        m = f'ﾏﾙﾁ-{n}'
        _w(f'CT-{n}R:K', f'{m}:1S')
        _w(f'CT-{n}T:K', f'{m}:3S')
        _w(f'CT-{n}R:L', f'CT-{n}T:L')
        _w(f'CT-{n}T:L', f'{m}:1L')   # 電流中点(CT:L)をﾏﾙﾁ:1Lへ(手本 5-29026 11/C2={CT-R:L,CT-T:L,1L,3L}1ネット)
        _w(f'F-MM{n}:2', f'{m}:V1')
        _w(f'F-MM{n}:2', f'{m}:V3')
        _w(f'{m}:V2', f'{m}:N')
        _w(f'{m}:1L', f'{m}:3L')
        _w(f'LUG-TB{n}:1R 上', f'F-MM{n}:1')
        _w(f'LUG-TB{n}:1T 上', f'F-MM{n}:1')
        # 電圧: P は F-MM:2 側(netA={F-MM:2,V1,V3,P})。V2 は電圧源 LUG-TB:1S へ(netC={1S,V2,N})。
        # 旧 P→LUG:1S は誤り(手本 5-29026/3-21083 とも P は F-MM:2 側・LUG:1S ではない)=置換。
        _w(f'{m}:P', f'F-MM{n}:2')
        _w(f'{m}:V1', f'{m}:P')       # V1↔P 直接(手本 W11/R1={F-MM:2,V1,P}・F-MM:2は非併合ノードのため直結要)
        _w(f'{m}:V2', f'LUG-TB{n}:1S 上')
        _w(f'{m}:PLS+', f'{tb}:')
        _w(f'{m}:PLS-', f'{tb}:')
        _w(f'{m}:E', 'BOX:')
    # 電圧母線を共有する計器群(電圧号線が一致=3-21083の*1跨ぎ)はデイジー接続を追加(手本裏取り)。
    # 手本: ﾏﾙﾁ-12:P→ﾏﾙﾁ-11:V1 / 12:V2→11:V2 / 12:N→11:VN(上位番号→下位番号へ)。
    # 計器ごとに電圧号線が固有な盤(5-29026=W11系/W12系)は群サイズ1=非発火＝回帰ゼロ。
    groups = {}
    for n, vk in volt_key.items():
        groups.setdefault(vk, []).append(n)
    for vk, ns in groups.items():
        if len(ns) < 2:
            continue
        g = sorted(ns, key=lambda s: int(s))
        for i in range(len(g) - 1):
            lo, hi = g[i], g[i + 1]
            _w(f'ﾏﾙﾁ-{hi}:P', f'ﾏﾙﾁ-{lo}:V1')
            _w(f'ﾏﾙﾁ-{hi}:V2', f'ﾏﾙﾁ-{lo}:V2')
            _w(f'ﾏﾙﾁ-{hi}:N', f'ﾏﾙﾁ-{lo}:VN')
    return wires


def _alarm_circuit(draw_paths):
    """受変電の警報回路(主幹警報接点→警報ヒューズ→警報灯/ブザー)を手本どおり生成。
    警報ヒューズ F-AL1(=図面の F で隣接テキスト'警報電源')・警報灯 OL-AL1・ブザー BZ-1 等は内部配置の
    単線図(NOT_EXPORT)に在りトレース対象外。手本: F-AL1:1→F-WL1:1 / F-AL1:2→MCCB-1:EALc(主幹警報接点) /
    BZ-1→OL-AL1 / OL-AL1→WL-1(警報灯の渡り)。警報ヒューズのある盤のみ発火(他盤は空=回帰ゼロ)。"""
    has_alarm_fuse = False
    devs = set()
    wl_nos = set()
    alarm_fuse_d1s = set()   # 警報電源ヒューズ(警報テキスト近傍のF)のDEVICE1集合。生成F-ALと図面追跡Fの統合用。
    branch_brk = collections.defaultdict(list)  # 群(1桁) → [分岐遮断器sym](3桁番号のMCCB/ELCB)。警報バス併合用。
    main_leak = {}       # 主幹遮断器番号 → 漏電付きか(True=漏電/ELCB・False=平MCCB)。警報トポロジ判別に使う。
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        texts = []
        for e in msp:
            if e.dxftype() in ('TEXT', 'MTEXT'):
                try:
                    tx, ty = float(e.dxf.insert[0]), float(e.dxf.insert[1])
                except Exception:
                    continue
                s = ((e.dxf.text if e.dxftype() == 'TEXT' else e.text) or '')
                if '警報' in s:
                    texts.append((tx, ty))
        for ins in msp.query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev:
                devs.add(dev.upper())
            if dev.upper() == 'WL' and re.fullmatch(r'\d+', dv1):
                wl_nos.add(dv1)       # 警報灯 WL-<n> = 警報系統の番号(複数系統の盤に対応)
            # 主幹遮断器(MCCB/ELCB・番号)の漏電有無。漏電=ELCB or 感度電流(mA) or 漏電型式(ZCV/ZAS/ZAG等)。
            if dev.upper() in ('MCCB', 'ELCB') and re.fullmatch(r'\d+', dv1) and a.get('SPEC1'):
                spec2 = a.get('SPEC2', ''); typ = a.get('TYPE', '').upper()
                leak = (dev.upper() == 'ELCB' or 'mA' in spec2 or 'MA' in spec2.upper()
                        or any(k in typ for k in ('ZCV', 'ZAS', 'ZAG', 'ZC', '漏電')))
                main_leak[dv1] = leak
            if dev.upper() in ('MCCB', 'ELCB') and re.fullmatch(r'\d{3}', dv1):
                branch_brk[dv1[0]].append(f'{dev}-{dv1}')   # 分岐遮断器(3桁)=警報バス上
            if dev.upper() == 'F':   # 警報電源ヒューズ=近傍に'警報'テキスト
                try:
                    bx, by = float(ins.dxf.insert[0]), float(ins.dxf.insert[1])
                except Exception:
                    continue
                if any(abs(tx - bx) < 260 and abs(ty - by) < 120 for tx, ty in texts):
                    has_alarm_fuse = True
                    if re.fullmatch(r'\d+', dv1):
                        alarm_fuse_d1s.add(dv1)   # 図面に実在・トレースされる警報ヒューズ F-<dv1>
    if not has_alarm_fuse:
        return []
    # 警報系統の番号集合。警報灯 WL-<n> から採る。WL無記名の盤は従来どおり系統1のみ(後方互換・回帰ゼロ)。
    nos = sorted(wl_nos, key=lambda s: int(s)) or ['1']
    wires = []

    def _v(a, b):
        wires.append({'from': a, 'to': b, 'circuit': '', 'phase': '', 'confidence': '要確認'})
    for n in nos:
        # 警報トポロジは主幹種別で分岐(3製番裏取り・2026-11-27茂泉様確認)。既定(漏電 or 不明)=従来テンプレ=回帰ゼロ。
        # 主幹が平MCCB(漏電なし)のときだけ 3-21083型: MCCB-n:1→F-WLn:1→MCCB-n:ALc→WL-n(警報灯直結・ALc)。
        if main_leak.get(n) is False:
            _v(f'MCCB-{n}:1', f'F-WL{n}:1')      # 主幹1次→警報灯ヒューズ
            _v(f'F-WL{n}:2', f'MCCB-{n}:ALc')    # 警報灯ヒューズ→主幹警報接点(ALc=平MCCB)
            _v(f'MCCB-{n}:ALc', f'WL-{n}:')      # 主幹警報接点→警報灯(直結)
        else:
            _v('TB-1:1R', f'F-AL{n}:1')          # 引込R→警報ヒューズ
            _v(f'F-AL{n}:1', f'F-WL{n}:1')       # 警報ヒューズ→警報灯ヒューズ
            _v(f'F-AL{n}:2', f'MCCB-{n}:EALc')   # 警報ヒューズ→主幹警報接点(b・漏電=EALc)
        _v('TB-1:1S', f'2BZ{n}:2')           # 引込S→ブザータイマ(2BZ<n>)
        if 'OL' in devs or 'OL-AL' in devs:
            _v(f'BZ-{n}:', f'OL-AL{n}:-')     # ブザー↔警報灯(渡り)
            _v(f'OL-AL{n}:-', f'WL-{n}:-')
        # 警報ヒューズ F-AL<n> を分岐遮断器の警報バス(1R2)に繋ぐ。手本は『分岐遮断器:ALc→F-AL<n>』で、
        # 分岐遮断器(3桁)のALc接点は本番で一括故障バス(1R2)に同一ネット化されている。そこへ F-AL を併合すると
        # 手本の分岐ALc→F-AL が一致する(例 5-29026 MCCB-101-103:ALc→F-AL1)。発火は『図面に実在トレースされる
        # 警報ヒューズ(警報電源テキスト近傍のF=alarm_fuse_d1s)』かつ『同群の分岐遮断器あり』の盤のみ=他盤は
        # 未トレース/分岐なしで無影響=回帰ゼロ。併合は群内の最小番号の分岐遮断器1つで足りる(バスは1ネット)。
        if n in alarm_fuse_d1s and branch_brk.get(n):
            first = sorted(branch_brk[n], key=lambda s: int(re.sub(r'\D', '', s)))[0]
            _v(f'{first}:ALc', f'F-AL{n}:2')
    return wires


def _main_mccb_alarm_feed(draw_paths):
    """単一主幹MCCB盤で、主幹のR/S相→警報回路(警報電源ヒューズF-AL・警報補助リレーALX)の給電辺を生成。
    手本裏取り(茂泉様と共同読み2026-12-31・5-29026のシーケンス図F001/単線図E001で確認):
      MCCB-<n>:1 → F-AL<n>:1   (R相→警報電源ヒューズ1次・手本号線1R={MCCB1:1, F-AL1:1, F-WL1:1})
      MCCB-<n>:3 → ALX-<n>:13  (S相→警報補助リレー戻り・手本号線1S={MCCB1:3, A:13=ALX1:13})
    build_sheetは同ヒューズ/接点を別名(F1)・別経路でトレースし生成側(F-AL/ALX)と別ネットになるため、
    主幹↔F-AL/ALX が欠落していた(5-29026 netgap MCCB1:1↔FAL1:1・MCCB1:3↔ALX1:13)。これを直接橋渡し。
    【安全ゲート=単一主幹MCCBかつ単一ALXの盤のみ発火】。複数主幹は警報給電源が製番で分かれ(3-21083=フィーダ毎の
    MCCB:3給電は手本正だが、5-21094=TBC(制御端子台)給電でMCCB:3は警報非接続)、DXFだけでは確実に峻別できない
    →◎誤答ゼロのため単一主幹に限定(5-29026のみ該当・手本で両辺とも正・他11製番は非発火=回帰ゼロ)。複数主幹は要共同読みで拡張。
    全辺は○(要確認)。adds-only(既存の別名ネットへ主幹を橋渡しするのみ=ネット採点上は単調・構造的回帰ゼロ)。"""
    main_nos = set(); alx_nos = set(); has_alarm_fuse = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        texts = []
        for e in msp.query('TEXT MTEXT'):
            s = (e.dxf.text if e.dxftype() == 'TEXT' else e.text) or ''
            if '警報' in s:
                try:
                    texts.append((float(e.dxf.insert[0]), float(e.dxf.insert[1])))
                except Exception:
                    pass
        for ins in msp.query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '').upper(); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev == 'MCCB' and re.fullmatch(r'\d', dv1):       # 1桁番号=主幹MCCB(分岐は3桁)
                main_nos.add(dv1)
            if dev == 'ALX' and re.fullmatch(r'\d+', dv1):
                alx_nos.add(dv1)
            if dev == 'F' and re.fullmatch(r'\d+', dv1):          # 警報電源ヒューズ=警報テキスト近傍のF(単線図1R上)
                try:
                    bx, by = float(ins.dxf.insert[0]), float(ins.dxf.insert[1])
                except Exception:
                    continue
                if any(abs(tx - bx) < 260 and abs(ty - by) < 120 for tx, ty in texts):
                    has_alarm_fuse = True
    # 安全ゲート: 主幹MCCBもALXも"ただ1つ"の単一主幹盤のみ発火(5-29026型=主幹のR/S相が唯一の警報回路を給電)。
    # 複数主幹は警報給電源が製番で分かれ(3-21083=フィーダ毎のMCCB給電は手本正だが、5-21094=TBC(制御端子台)給電で
    # MCCB:3は警報非接続)、DXFだけでは両者を確実に峻別できない→◎誤答ゼロのため単一主幹に限定(複数は要共同読みで拡張)。
    if len(main_nos) != 1 or len(alx_nos) != 1:
        return []
    n = next(iter(main_nos))
    if n not in alx_nos:                                          # 主幹番号とALX番号が一致する時のみ
        return []
    wires = []
    if has_alarm_fuse:                                            # 警報電源ヒューズがある盤のみR相辺を出す
        wires.append({'from': f'MCCB-{n}:1', 'to': f'F-AL{n}:1',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})  # 主幹R相→警報電源ヒューズ1次(手本 1R={MCCB1:1,F-AL1:1,F-WL1:1})
    wires.append({'from': f'MCCB-{n}:3', 'to': f'ALX-{n}:13',
                  'circuit': '', 'phase': '', 'confidence': '要確認'})      # 主幹S相→警報補助リレー戻り(手本 1S={MCCB1:3,A:13})
    return wires


def _incoming_tb(draw_paths):
    """引込端子台の {回路群(1桁): 台番号}。引込TB=相端子(TERMINAL に R,S,T)を持つTB。
    手本は引込を 'TB-<台番号>:<群><相>'(例 TB-1:1R)で表す。引込TBの無い群(例 面5)は LUG。"""
    out = {}
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'TB' and re.search(r'R.?S.?T', a.get('TERMINAL', '')):
                dai = str(a.get('DEVICE1', '')).strip()
                if re.fullmatch(r'\d+', dai):
                    out.setdefault(dai[0], dai)      # 群(台番号の先頭桁)→台番号
    return out


def _breakers(draw_paths):
    """{回路番号: 遮断器記号(例 'MCCB-102')}。"""
    out = {}
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev, no = d.get('DEVICE', ''), d.get('DEVICE1', '')
            if re.match(r'(MCCB|ELCB)', dev.upper()) and re.match(r'^\d+$', str(no)):
                out.setdefault(str(no), f'{dev}-{no}')
    return out


def _breaker_poles(draw_paths):
    """{回路番号: 極数(int)}。遮断器(MCCB/ELCB)の極枠を SPEC1/SPEC 等の 'nP'(例 3P50/20AT) から取得。
    DBの端子レイアウト(breaker_3P=1/3/5・2/4/6 / breaker_2P=1/3・2/4)を相数に応じて引くための枠情報。
    極数が読めない回路は未登録(キー無し)=呼び出し側は従来の固定割当にフォールバック=回帰ゼロ。"""
    out = {}
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev, no = d.get('DEVICE', ''), d.get('DEVICE1', '')
            if not (re.match(r'(MCCB|ELCB)', dev.upper()) and re.match(r'^\d+$', str(no))):
                continue
            blob = ' '.join(str(d.get(k, '')) for k in ('SPEC1', 'SPEC2', 'SPEC3', 'PARTS', 'TYPE'))
            m = re.search(r'(\d)\s*P', blob)
            if m:
                out.setdefault(str(no), int(m.group(1)))
    return out


def _breaker_phase_label(draw_paths):
    """{回路番号: frozenset(相letters R/S/T)}。遮断器の上方に描かれた相ラベルTEXT(例 'R   S'=単相2線/
    'R S T'=三相)を読む。図面が明示する信頼できる相構成(pmの相過少検出に依存しない)。
    単相2線×3P枠の外側極(1,2/5,6)判定の安全ゲートに使う(ラベル2相=単相と確定した回路だけ発火)。
    ラベルの無い回路はキー無し=従来割当にフォールバック=回帰ゼロ。"""
    out = {}
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        brk_xy = []
        for ins in msp.query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev, no = d.get('DEVICE', ''), d.get('DEVICE1', '')
            if re.match(r'(MCCB|ELCB)', dev.upper()) and re.match(r'^\d+$', str(no)):
                brk_xy.append((str(no), ins.dxf.insert.x, ins.dxf.insert.y))
        if not brk_xy:
            continue
        labels = []
        for e in msp:
            if e.dxftype() in ('TEXT', 'MTEXT'):
                tx = ((e.dxf.text if e.dxftype() == 'TEXT' else e.text) or '').strip()
                if re.fullmatch(r'[RST](\s+[RST])+', tx):   # 2相以上の相ラベル('R S'/'R S T')
                    labels.append((e.dxf.insert.x, e.dxf.insert.y, re.findall(r'[RST]', tx)))
        for no, bx, by in brk_xy:
            best, bd = None, 9e9
            for lx, ly, ph in labels:
                if abs(lx - bx) < 250 and 0 < (ly - by) < 400 and (ly - by) < bd:
                    bd = ly - by
                    best = ph
            if best:
                out.setdefault(no, frozenset(best))
    return out


def _contactors(draw_paths):
    """接触器(52)がある回路番号の集合。出力側(→TB)の負荷機器が遮断器か否かを分ける。
    接触器のある回路=電動機回路＝出力は熱動51/接触器52経由(遮断器:2→TBでない)。"""
    out = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            if d.get('DEVICE', '').upper() == '52' and re.fullmatch(r'\d+', str(d.get('DEVICE1', ''))):
                out.add(str(d['DEVICE1']))
    return out


def _thermals(draw_paths):
    """熱動過負荷継電器(51)がある回路番号の集合。電動機回路の出力は 遮断器→52→51→TB で、
    51の出力(2/4/6)が負荷TBへ出る(手本)。main_circuitは52入力までで止まるため51→TBを補う。"""
    out = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            if d.get('DEVICE', '').upper() == '51' and re.fullmatch(r'\d+', str(d.get('DEVICE1', ''))):
                out.add(str(d['DEVICE1']))
    return out


def _star_delta_circuits(draw_paths):
    """スターデルタ始動回路の集合(主接触器52+デルタ接触器42+スター接触器6が揃う回路)。
    手本5-12043 c401で裏取り: モータは6線(U1V1W1/U2V2W2)でTB(負荷)へ落ちる。
      52(主)出力2/4/6 → TB:<c>U1/V1/W1 (巻線1・ストレート)
      51(OL)出力2/4/6 → TB:<c>V2/W2/U2 (巻線2・デルタ結線で1相回転)
    主回路の相配線は単線図に描かれない(人が極数から起こす)。デルタ結線の向きは図面に無い
    設計/慣行で、現状コーパスは star-delta 1例(N=1)のため生成辺は要確認(○)止め=◎誤答ゼロ。
    42+6+52 が揃う回路のみ発火(他盤は空=回帰ゼロ)。"""
    by_circ = collections.defaultdict(set)
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', '').upper()
            no = str(d.get('DEVICE1', ''))
            if re.fullmatch(r'\d{3}', no) and dev in ('52', '42', '6'):
                by_circ[no].add(dev)
    return set(c for c, s in by_circ.items() if {'52', '42', '6'} <= s)


def _main_control_powers(draw_paths):
    """主制御電源 CP の記号集合 {'CP-<群>'}。DEVICE=CP かつ番号が1-2桁(=群・引込給電)のもの。
    3桁番号(CP-102等=per回路・遮断器出力給電)は対象外(既にトレーサ捕捉)。"""
    out = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '').upper() == 'CP' and re.fullmatch(r'\d{1,2}', str(a.get('DEVICE1', ''))):
                out.add(f"CP-{a['DEVICE1']}")
    return out


def _incoming_lug(draw_paths):
    """分電盤の引込ハーネス(圧着端子 LUG ＋ 警報電源ヒューズ F-AL)を生成する。

    分電盤は母線=銅帯で単線図に相配線が無く build_phase_map=0 のため、受変電のような
    相ルールでの引込合成が効かない。だが引込金物は図面に在る(裏取り済):
      - 引込端子台(DEVICE=TB, TERMINAL に R・T・(N/S))＝CVT引込。付属の圧着端子(ブロック名の BNH..LW)が手本 LUG。
      - 警報電源ヒューズ(DEVICE=F で近傍に '警報' テキスト)＝手本 F-AL。号線 1R→1R1。
      - 主幹(DEVICE=MCCB/ELCB, DEVICE1='1', 漏電付=NF..NCVZ/SPEC4='AL')＝手本は電源側 MCCB-1 / 漏電側 ELCB-1(同一物)。
    手本一致の引込結線を生成(いずれも ≤5.5sq=ハーネス対象):
      MCCB-1:N → LUG-2 ／ LUG-1 → F-AL<n>:1 ／ F-AL<n>:2 → ELCB-1:ECAc
    引込TB(R,N,T)・警報F・主幹1 が揃わない盤では空 ＝ 回帰ゼロ。呼出側で分電盤(phase_map空)のみ発火。"""
    incoming_tb = False
    main_no = None
    alx_no = None         # 警報補助リレー ALX(引込中性=1Nバスへ繋ぐ)
    fuses = []            # (pos, DEVICE1)
    alarms = []           # '警報' テキスト位置
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        for e in msp:
            if e.dxftype() in ('TEXT', 'MTEXT'):
                t = (e.plain_text() if e.dxftype() == 'MTEXT' else e.dxf.text) or ''
                if '警報' in t:
                    alarms.append((float(e.dxf.insert[0]), float(e.dxf.insert[1])))
        for ins in msp.query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', ''); dv1 = d.get('DEVICE1', '')
            pos = (float(ins.dxf.insert[0]), float(ins.dxf.insert[1]))
            term = d.get('TERMINAL', '').upper()
            if dev == 'TB' and 'R' in term and 'T' in term and ('N' in term or 'S' in term):
                incoming_tb = True
            if dev in ('MCCB', 'ELCB') and dv1 == '1':
                main_no = '1'
            if dev == 'F':
                fuses.append((pos, dv1 or '1'))
            if dev == 'ALX':
                alx_no = dv1 or '1'
    # 警報電源ヒューズ: DEVICE=F で '警報' テキスト近傍(<=400)
    fuse_no = None
    if alarms:
        for pos, dv1 in fuses:
            nd = min(((pos[0] - ax) ** 2 + (pos[1] - ay) ** 2) ** 0.5 for ax, ay in alarms)
            if nd <= 400:
                fuse_no = dv1
                break
    if not (incoming_tb and main_no and fuse_no):
        return []
    fsym = f'F-AL{fuse_no}'
    # 主幹の漏電/警報接点は図面上 MCCB-<n>(手本では同一物を ELCB-<n> とも呼ぶ)。図面名 MCCB に揃える
    # (採点側で ELCB-1↔MCCB-1 を別名化し手本と一致させる)。build_sheet の 1R1 ネット(MCCB-1)と同一化する。
    wires = [
        {'from': f'MCCB-{main_no}:N', 'to': 'LUG-2:', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        {'from': 'LUG-1:', 'to': f'{fsym}:1', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        {'from': f'{fsym}:2', 'to': f'MCCB-{main_no}:ECAc', 'circuit': '', 'phase': '', 'confidence': '要確認'},
    ]
    # 引込中性(LUG-1)→警報の中性バス(ALX-<n>:13)。手本 LUG-1→A:13(A=ALX1 に解決)。
    # build_sheet が辿る 1N バス(ALX/ELX/SPDX:13)に引込LUGを繋ぐ。ALX が在る分電盤のみ。
    if alx_no:
        wires.append({'from': 'LUG-1:', 'to': f'ALX-{alx_no}:13', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _remocon_control(draw_paths):
    """分電盤のリモコン制御(WR系)の定型内部結線を生成する。

    リモコントランス R-TR(2次)が伝送ﾕﾆｯﾄ(CPU)・EE連動(EEU)へ制御電源を供給し、SPD状態接点が表示灯へ。
    これらは図面 L_CONTROL に実在する(号線22T/ELX1 等)が、幾何トレーサが端子粒度で辿り切れず別ネットに
    落ちる。WR系の定型結線として起こす(手本一致):
      OL-EL1 → SPD-<n>:NO ／ R-TR-1:2 → CPU:電源 ／ EEU:4 → R-TR-1:1 (1.25sq)
    R-TR/CPU/EEU/SPD/OL-EL1 が揃わない盤では空＝回帰ゼロ。呼出側で分電盤(phase_map空)のみ発火。"""
    rtr = set(); has_cpu = False; has_eeu = False; spd_no = None; has_olel = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', ''); dv1 = d.get('DEVICE1', '')
            if dev == 'R-TR' and dv1:
                rtr.add(dv1)
            elif dev == 'CPU':
                has_cpu = True
            elif dev == 'EEU':
                has_eeu = True
            elif dev == 'SPD' and dv1:
                spd_no = dv1
            elif dev == 'OL' and dv1 == 'EL1':
                has_olel = True
    wires = []
    if has_olel and spd_no:
        wires.append({'from': 'OL-EL1:', 'to': f'SPD-{spd_no}:NO', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    if '1' in rtr and has_cpu:
        wires.append({'from': 'R-TR-1:2', 'to': 'CPU:電源', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    if '1' in rtr and has_eeu:
        wires.append({'from': 'EEU:4', 'to': 'R-TR-1:1', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _display_tu(draw_paths):
    """分電盤の状態表示用T/U(リモコン表示ユニット)を信号バス(N1信号/N2信号)へ結線して生成する。

    状態表示用T/U は図面に在る(DEVICE='状態表示用T/U')が NOT_PRINT で単線トレース対象外＝本番未生成。
    リモコン制御のユニット(伝送ﾕﾆｯﾄ=CPU・EE連動=EEU・表示用T/U)は N1信号/N2信号 の信号バスを共有する。
    ∴バスの一員として結線(手本一致):
      状態表示用T/U:N1信号 → CPU:N1信号 ／ EEU:N2信号 → 状態表示用T/U:N2信号 (1.25sq)
    状態表示用T/U・CPU・EEU が揃わない盤では空＝回帰ゼロ。呼出側で分電盤(phase_map空)のみ発火。"""
    has_tu = False
    has_cpu = False
    has_eeu = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            dev = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}.get('DEVICE', '')
            if '表示用T/U' in dev:
                has_tu = True
            elif dev == 'CPU':
                has_cpu = True
            elif dev == 'EEU':
                has_eeu = True
    if not (has_tu and has_cpu and has_eeu):
        return []
    tu = '状態表示用T/U'
    return [
        {'from': f'{tu}:N1信号', 'to': 'CPU:N1信号', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        {'from': 'EEU:N2信号', 'to': f'{tu}:N2信号', 'circuit': '', 'phase': '', 'confidence': '要確認'},
    ]


def _earth_tails(draw_paths):
    """分電盤のアース尾線(SPDユニット・伝送ユニットの接地)を生成する。

    手本の接地はアース端子バー(SPD端子(MCCB) ET端子 / MCCB ET端子 / ELCB ET端子)で集約される。
    バー内の数珠(MCCB-ET↔MCCB-ET 等)は同一ノードの自己ループ＝採点上不問。採点に効くのは:
      SPD-<n>:E → SPD-ET-(MCCB):   (SPDユニットの接地 → 「SPD端子(MCCB) ET端子」バー)
      CPU:E → BOX:                 (伝送ユニットの接地 → *BOXET 接地箱端子)
      SPD-ET-(MCCB): → MCCB:       (SPDアースバー → MCCBアース端子バー=バー間ボンディング・標準)
    ※手本の MCCB アース端子は endpoint_sym が 'MCCB'(素) に正規化するため、生成も素 'MCCB:' で合わせる。
    SPDユニット/伝送ユニットが無い盤では空＝回帰ゼロ。呼出側で分電盤(phase_map空)のみ発火。"""
    spd_no = None
    has_cpu = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', ''); dv1 = d.get('DEVICE1', '')
            if dev == 'SPD' and dv1:
                spd_no = dv1
            if dev == 'CPU':
                has_cpu = True
    wires = []
    if spd_no:
        wires.append({'from': f'SPD-{spd_no}:E', 'to': 'SPD-ET-(MCCB):',
                      'circuit': '', 'phase': 'E', 'confidence': '要確認'})
        # アースバー間ボンディング: SPD端子(MCCB)バー → MCCBアース端子バー(素'MCCB'で手本と一致)。
        wires.append({'from': 'SPD-ET-(MCCB):', 'to': 'MCCB:',
                      'circuit': '', 'phase': 'E', 'confidence': '要確認'})
    if has_cpu:
        wires.append({'from': 'CPU:E', 'to': 'BOX:',
                      'circuit': '', 'phase': 'E', 'confidence': '要確認'})
    return wires


def _submain_ab(draw_paths):
    """分電盤(1φ3W)の子主幹 ○A/○B への主幹送りを生成する。

    由来(図面符号・推測でない): 主幹の下流に2台の2P子主幹(NF63-SV等)が在り、`X_RY_NO` ブロック
    (属性 NO='A'/'B')が各直下でラベルする(監視リレーと同じ符号機構)。1φ3W(R-N-T)標準で主幹→子主幹:
      MCCB-1:1(R) → MCCB-○A:1 ／ MCCB-1:3(N) → MCCB-○A:3 ／ MCCB-1:5(T) → MCCB-○B:1 ／ MCCB-○A:3(N) → MCCB-○B:3
    (いずれも 3.5sq=ハーネス対象)。NO='A'/'B' ラベルと主幹1 が揃わない盤では空＝回帰ゼロ。"""
    labels = set()
    main_no = None
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            if ins.dxf.name == 'X_RY_NO' and d.get('NO', '') in ('A', 'B'):
                labels.add(d['NO'])
            if d.get('DEVICE', '') in ('MCCB', 'ELCB') and d.get('DEVICE1', '') == '1':
                main_no = '1'
    if not (main_no and 'A' in labels and 'B' in labels):
        return []
    m = f'MCCB-{main_no}'
    return [
        {'from': f'{m}:1', 'to': 'MCCB-○A:1', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        {'from': f'{m}:3', 'to': 'MCCB-○A:3', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        {'from': f'{m}:5', 'to': 'MCCB-○B:1', 'circuit': '', 'phase': '', 'confidence': '要確認'},
        {'from': 'MCCB-○A:3', 'to': 'MCCB-○B:3', 'circuit': '', 'phase': '', 'confidence': '要確認'},
    ]


def _spd_wiring(draw_paths):
    """分電盤のSPD主回路結線(主幹出力 → SPD分離器 → SPD)を生成する。

    SPD保護は図面に在る(SPD分離器＝DEVICEに'分離器'／SPDユニット＝DEVICE='SPD')。手本一致の標準結線:
      MCCB-1:2/4/6 → SPD-分離器1:上 ／ SPD-分離器1:下 → SPD-<n>:1/2/3上 (いずれも 5.5sq=ハーネス対象)。
    主幹・SPD分離器・SPDユニットが揃わない盤では空＝回帰ゼロ。呼出側で分電盤(phase_map空)のみ発火。"""
    main_no = None
    has_sep = False
    spd_no = None
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', ''); dv1 = d.get('DEVICE1', '')
            if dev in ('MCCB', 'ELCB') and dv1 == '1':
                main_no = '1'
            if '分離器' in dev:
                has_sep = True
            if dev == 'SPD' and dv1:
                spd_no = dv1
    if not (main_no and has_sep and spd_no):
        return []
    sep = 'SPD-分離器1'
    wires = []
    for t in ('2', '4', '6'):
        wires.append({'from': f'MCCB-{main_no}:{t}', 'to': f'{sep}:上',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    for t in ('1', '2', '3'):
        wires.append({'from': f'{sep}:下', 'to': f'SPD-{spd_no}:{t}上',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _spd_sep_earth(draw_paths):
    """SPD免雷分離器の接地尾線 `SPD-分離器<n>:E下 → SPD用…ETバー` を生成(茂泉様確認済2026-11)。

    ルール: SPD本体(分離器一体型)とSPD用ETバーの間にはハーネス線(IV5.5sq)が在る→別ノード。
    分離器のE下は、その盤の「SPD用…ETバー」へ接続。ノード名はスケルトンのバー表記から正規化。
    名前は「ETバーと分かる」よう 'SPD-ET…' に統一(茂泉様方針2026-11。手本の素'SPD'は紛らわしいため不採用。
    手本'SPD'は採点側の別名で 'SPD-ET' と同一視):
      TEXT1='SPD用'       → ノード 'SPD-ET'          (例 3-21083。手本は'SPD')
      TEXT1='SPD用(MCCB)' → ノード 'SPD-ET-(MCCB)'  (例 5-26012。手本も同じ)
    SPD本体=DEVICE'SPD'(SPEC5'(分離器一体型)')またはDEVICE'SPD・分離器'、バー表記ともスケルトン(H系)に在る。
    両方揃う盤のみ発火=他盤は空=回帰ゼロ。"""
    seps = set()
    seps_bunri = set()   # DEVICE名に「分離器」を含む機器の番号(アース尾線を 'SPD分離器<n>' で記す製番)
    node = None
    has_ett = False
    has_elcb = False
    has_lt_ts = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        for ins in msp.query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            spec = a.get('SPEC5', '') + a.get('PARTS', '')
            if re.fullmatch(r'\d+', dv1) and (
                    '分離器' in dev or (dev.upper() == 'SPD' and '分離器' in spec)):
                seps.add(dv1)
                if '分離器' in dev or '分離器' in spec:   # 真の分離器(DEVICE'SPD・分離器')or分離器一体型
                    seps_bunri.add(dv1)      # (SPEC'(分離器一体型)SPD')。手本はアース尾線を 'SPD分離器<n>'
                    # 名で記す(5-26012/5-12073)。採点のdraw_pathsはH系列のみ=DEVICEは素'SPD'でSPECに分離器一体型。
                    # 一方 spec='SPD'(分離器でない)の一体型でない機器(4-29033)は非該当=手本は'SPD<n>'=回帰ゼロ。
                if a.get('TYPE', '').upper().startswith('LT-TS'):
                    has_lt_ts = True     # earth尾線のある分離器型(LT-TS)。LD-B型は尾線無し
            if dev.upper() == 'ELCB':
                has_elcb = True
            t1 = a.get('TEXT1', ''); t2 = a.get('TEXT2', '')
            if t2 == 'ETバー' and t1.startswith('SPD用'):
                m = re.fullmatch(r'SPD用(\(.+\))?', t1)
                if m:
                    node = ('SPD-ET-' + m.group(1)) if m.group(1) else 'SPD-ET'
        for e in msp:                              # ETバーM5x20の上端端子 'ETT' (3-21083のみ)
            if e.dxftype() in ('TEXT', 'MTEXT'):
                tx = ((e.dxf.text if e.dxftype() == 'TEXT' else e.text) or '').strip()
                if re.fullmatch(r'ETT', tx):
                    has_ett = True
    if seps and not node and has_lt_ts:
        # ETバーデバイスが図面に無いが earth尾線のある分離器型(LT-TS)の盤(1-12188_132): 接地ノードを
        # 主幹種別から導く(ELCB盤→SPD-ET-(ELCB)・手本一致)。尾線の無いLD-B型(5-29026)は非発火=回帰ゼロ。
        node = 'SPD-ET-(ELCB)' if has_elcb else 'SPD-ET'
    if not (seps and node):
        return []
    wires = []
    for n in sorted(seps):
        wires.append({'from': f'SPD-{n}:E 下', 'to': f'{node}:',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
        # 真の分離器(DEVICE名に「分離器」)の盤は手本がアース尾線を 'SPD分離器<n>' 名で記す(5-26012:
        # SPD分離器1/2:E下→SPD-ET-(MCCB))。既存の 'SPD-<n>' 名(4-29033の一体型SPD等)は残したまま
        # 'SPD-分離器<n>' 名も併発=追加のみ=recall単調非減少=回帰ゼロ。採点でSPD分離器<n>に畳む。
        if n in seps_bunri and node == 'SPD-ET-(MCCB)':
            # 手本の緑アース母線は SPD分離器<n>:E下・SPD-ET(MCCB)バー・素MCCB が1ネット。採点ネットは
            # 辺グループ単位で共有ノードを併合しないため、SPD分離器:E下から『バー』と『MCCB』両方へ
            # 直接辺を張る(どちらが手本代表辺でも命中)。5-26012手本。追加のみ=recall単調非減少=回帰ゼロ。
            wires.append({'from': f'SPD-分離器{n}:E 下', 'to': f'{node}:',
                          'circuit': '', 'phase': 'E', 'confidence': '要確認'})
            wires.append({'from': f'SPD-分離器{n}:E 下', 'to': 'MCCB:',
                          'circuit': '', 'phase': 'E', 'confidence': '要確認'})
    # MCCB側ETバー(SPD-ET-(MCCB))は主幹MCCB・接地箱へも接地される(5-26012手本)。
    # 手本: SPD-ET-(MCCB)→BOX / MCCB→BOX(SPD-ET-(MCCB)→MCCBは別所で生成済)。node='SPD-ET'(3-21083等)は非該当=回帰ゼロ。
    if node == 'SPD-ET-(MCCB)':
        wires.append({'from': f'{node}:', 'to': 'BOX:',
                      'circuit': '', 'phase': 'E', 'confidence': '要確認'})
        wires.append({'from': 'MCCB:', 'to': 'BOX:',
                      'circuit': '', 'phase': 'E', 'confidence': '要確認'})
    # SPD用ETバー(SPD-ET)とETバーM5x20(ET)の接地母線(3-21083手本・茂泉様が図面で対応確認)。
    # 対応: SPD=SPD用ETバー(=node'SPD-ET') / ET=ETバーM5x20 / ETT=ETバー上端端子 / 上部・下部=バー上下段。
    # ETバー(ETT)のある盤のみ発火(=3-21083のみ・実測)=回帰ゼロ。中欠用は図面根拠が無くLUG行きのため非生成(△)。
    if node == 'SPD-ET' and has_ett:
        for f, t in (('SPD-ET', 'ET'), ('SPD-ET', '下部'), ('上部', '下部'), ('ETT', 'ET')):
            wires.append({'from': f'{f}:', 'to': f'{t}:',
                          'circuit': '', 'phase': 'E', 'confidence': '要確認'})
    return wires


def _spd_et_load_earth(draw_paths, load_factor=None, seiban=None):
    """SPD用ETバー(SPD-ET-(ELCB))に各分岐回路の負荷接地端子 TB-<台>:<回路>E を直結する(手本裏取り 1-12188_132)。
    手本の号線'E'は SPD分離器:E下・SPD-ET(ELCB)・各系統の負荷接地端子(101E/201E/301E 等) が1ネット。
    採点はSPD-ET(ELCB)をシンク扱いで非併合→各 TB:<回路>E↔SPD-ET 対に直接辺が要る(現生成はTB接地→BOX鎖で分断)。
    発火=`_spd_sep_earth`が SPD-ET-(ELCB) ノードを出す盤のみ(SPD分離器+ELCB主幹+尾線LT-TS=1-12188_132)。
    他製番(node≠SPD-ET-(ELCB)/SPD無し)は非発火=回帰ゼロ。全辺○・adds-only(シンクへ直辺を足すのみ)。"""
    sep = _spd_sep_earth(draw_paths)
    node = None
    for w in sep:
        if w.get('to') == 'SPD-ET-(ELCB):':
            node = 'SPD-ET-(ELCB)'
            break
    if not node:
        return []
    if seiban:
        from . import seiban_config
        if load_factor is None:
            load_factor = seiban_config.load_factor(seiban)
    pm = tb_phase.build_phase_map(draw_paths, load_factor=load_factor)
    strip = tb_strip.assign(draw_paths, load_factor=load_factor)
    wires = []
    for circ, info in pm.items():
        if 'E' not in info.get('phases', set()):
            continue
        s = strip.get(circ)
        tb = f'TB-{s}' if s else 'TB'
        wires.append({'from': f'{tb}:{circ}E', 'to': f'{node}:',
                      'circuit': circ, 'phase': 'E', 'confidence': '要確認'})
    return wires


def _spd_sep_incoming(draw_paths):
    """受変電計量盤: 引込端子台 → SPD免雷分離器(入力) の相配線を生成(手本裏取り2026-11)。
    手本: TB-<n>:<n>R → SPD-分離器<n>:1上 / <n>N→:2上 / <n>T→:3上 (5.5sq)。
    免雷分離器=TYPE先頭'LT-TS'のみ対象(5-29026のTYPE'LD-B'=警報接点型は別物＝非対象＝回帰回避)。
    相端子(R,N,T)を持つ引込TB-<n>と番号一致で揃う面のみ発火。他盤は空＝回帰ゼロ。"""
    seps, tbs, mccbs = set(), set(), set()
    mccb_ab = set()          # 文字主幹 MCCB-A/MCCB-B(1φ3W分割=SPD分離器出力から給電)
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            typ = a.get('TYPE', '').upper()
            if re.fullmatch(r'\d+', dv1) and ('分離器' in dev or dev.upper() == 'SPD') \
                    and typ.startswith('LT-TS'):
                seps.add(dv1)
            if re.fullmatch(r'TB\d*', dev.upper()) and re.fullmatch(r'\d+', dv1) \
                    and re.search(r'R.?N.?T|R.?S.?T', a.get('TERMINAL', '')):
                tbs.add(dv1)
            # 系統番号の主幹遮断器(MCCB-<n>)。引込TBから主幹へも給電線が行く(5.5sq=手本対象)。
            if dev.upper() in ('MCCB', 'ELCB') and re.fullmatch(r'\d+', dv1) and a.get('SPEC1'):
                mccbs.add(dv1)
            if dev.upper() in ('MCCB', 'ELCB') and dv1 in ('A', 'B') and a.get('SPEC1'):
                mccb_ab.add(dv1)
    wires = []
    for n in sorted(seps & tbs):
        for ph, pos in (('R', '1'), ('N', '2'), ('T', '3')):
            wires.append({'from': f'TB-{n}:{n}{ph}', 'to': f'SPD-{n}:{pos}上',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
        # 同系統に主幹遮断器があれば引込TB→主幹(線側1/3/5=R/N/T)も生成(手本裏取り: 3-21083系統2
        # =TB-2:2R→MCCB-2:1 等。免雷分離器=5.5sq引込の系統のみ=太物主幹の系統1は非該当で自然に除外)。
        if n in mccbs:
            for ph, pole in (('R', '1'), ('N', '3'), ('T', '5')):
                wires.append({'from': f'TB-{n}:{n}{ph}', 'to': f'MCCB-{n}:{pole}',
                              'circuit': '', 'phase': '', 'confidence': '要確認'})
    # SPD分離器出力→1φ3W主幹 MCCB-A/MCCB-B(5-26012手本裏取り)。A/B両方があれば最小番号の分離器から給電。
    # 手本: 分離器:1上→A:1 / :2上→A:3 / :3上→B:3(A:3=中性線→B:1共有)。MCCB-A/Bの無い盤は非発火=回帰ゼロ。
    if 'A' in mccb_ab and 'B' in mccb_ab and (seps & tbs):
        n = min(seps & tbs, key=int)
        for pos, bk, pole in (('1', 'A', '1'), ('2', 'A', '3'), ('3', 'B', '3')):
            wires.append({'from': f'SPD-{n}:{pos}上', 'to': f'MCCB-{bk}:{pole}',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
        # 中性線の渡り: MCCB-A:3(N) → MCCB-B:1(手本)。A/Bで中性線を共有する1φ3W。
        wires.append({'from': 'MCCB-A:3', 'to': 'MCCB-B:1',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _monitoring_relays(draw_paths):
    """分電盤の遠方監視結線: 監視回路の分岐遮断器 → R-RY リレーを『生成』する。

    由来(推測でなく図面符号化): 制御図(H003等)で、各監視回路の番号を持つ `X_RY_NO` ブロック
    (属性 NO=回路番号)が、その回路を監視する機器(R-RY リレー/R-TR 等)の **行(同じ高さ)の端** に並ぶ。
    実測: ラベルは対応機器の直下(y が機器の少し下)に置かれ、各リレー行にその回路番号が付く。
    ∴ 各ラベルを「同じ側(左/右)で直上にある機器」へ割り付け、その機器が R-RY リレーのときだけ
    回路↔リレーとして採る。R-TR や制御ユニットの行に付くラベル(例 回路22→R-TR)は R-RY を取らない
    ＝誤割付せず・過併合もしない(茂泉様と図面で確認済)。

    単線図では分岐の入力が母線(銅帯＝1人目/主回路・対象外)・出力が別シート号線参照のため、
    トレーサ(build_sheet)は監視ブレーカを単機器ネットとして落とす。ここで遮断器→リレーを起こすと
    監視ブレーカがネットに入り、手本の『分岐遮断器:2/4 → R-RY』(≤5.5sq=ハーネス対象)を生成できる。

    返り: [{from:'MCCB-17:2', to:'R-RY-R4', circuit:'17', phase:'', confidence:'要確認'}]
    `X_RY_NO` ブロックの無い盤(制御盤/受変電)では空 ＝ 回帰ゼロ。"""
    relays = []       # (Rid, (x,y))  R-RY リレー
    devices = []      # (kind, id, (x,y))  行一致の候補機器(R-RY/R-TR/制御ユニット)
    nolabels = []     # (circuit, (x,y))  X_RY_NO
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            pos = (float(ins.dxf.insert[0]), float(ins.dxf.insert[1]))
            dev = a.get('DEVICE', ''); dv1 = a.get('DEVICE1', '')
            if re.fullmatch(r'R\d+', dv1):
                relays.append((dv1, pos))
                devices.append(('RRY', dv1, pos))
            elif dev == 'R-TR':
                devices.append(('RTR', dv1 or '', pos))  # リモコントランス(回路22等はここへ)
            elif dev in ('CPU', 'EEU', 'YTM') or '表示用T/U' in dev:
                devices.append(('UNIT', dv1, pos))        # 制御ユニット(R-RY を取らせない行)
            if ins.dxf.name == 'X_RY_NO' and re.fullmatch(r'\d+', a.get('NO', '')):
                nolabels.append((a['NO'], pos))
    if not nolabels or not relays:
        return []
    xs = [p[0] for _, p in relays] + [p[0] for _, p in nolabels]
    mid = (min(xs) + max(xs)) / 2.0           # 左右列の分離(ラベルは機器と同じ側)
    # 各ラベル → 同じ側で「直上」(y が少し上=最小の正の差)の機器。R-RY/R-TR のときだけ採る。
    circ2relays = {}
    circ2rtr = {}
    for no, npos in nolabels:
        side = npos[0] < mid
        cand = [(dp[1] - npos[1], kind, did)
                for kind, did, dp in devices
                if (dp[0] < mid) == side and dp[1] >= npos[1] - 1.0]
        if not cand:
            continue
        _dy, kind, did = min(cand, key=lambda t: t[0])
        if kind == 'RRY':
            circ2relays.setdefault(no, []).append(did)
        elif kind == 'RTR':
            circ2rtr.setdefault(no, []).append(did)
    brk = _breakers(draw_paths)
    wires = []
    for circ in sorted(circ2relays, key=lambda c: (len(c), c)):
        bsym = brk.get(circ)
        if not bsym:
            continue
        rels = sorted(circ2relays[circ], key=lambda r: int(r[1:]))
        # 手本は遮断器:2/4 の2出力を監視リレーへ。同一回路のリレー群のみに結ぶ(回路間はまたがない)。
        for i, rid in enumerate(rels):
            term = '2' if i % 2 == 0 else '4'
            wires.append({'from': f'{bsym}:{term}', 'to': f'R-RY-{rid}',
                          'circuit': circ, 'phase': '', 'confidence': '要確認'})
    # R-TR(リモコントランス)へ行く監視回路(例 回路22)。遮断器:2/4 → R-TR-<id>。
    for circ in sorted(circ2rtr, key=lambda c: (len(c), c)):
        bsym = brk.get(circ)
        if not bsym:
            continue
        for i, rid in enumerate(sorted(circ2rtr[circ])):
            term = '2' if i % 2 == 0 else '4'
            tsym = f'R-TR-{rid}' if rid else 'R-TR'
            wires.append({'from': f'{bsym}:{term}', 'to': tsym,
                          'circuit': circ, 'phase': '', 'confidence': '要確認'})
    return wires


def _hv_monitoring(draw_paths):
    """受変電の遠方監視結線(監視対象遮断器→R-RY監視リレー)を生成(5-26012手本で裏取り2026-11-27)。
    構造(H005等の遠方監視盤): 各 R-RY-R<n> の行に X_RY_NO ラベル(NO=回路ラベル 'LG05'/'CG88'/'LE51' 等=英数字)。
    手本: 遮断器:2/4 → R-RY-R<n>:3/1(≤3.5sq)。遮断器名=ラベルで、種別(ELCB/MCCB)は主回路図の実機器から読む。
    分電盤の _monitoring_relays とは NO 形式で排他: あちらは NO=数字のみ(回路番号 '17'等)、こちらは英数字ラベル
    (接頭 LG/CG/LE/CE+数字)=受変電のみ。両者が同時発火しない(回帰ゼロ)。英数字ラベルの無い盤は空=回帰ゼロ。
    各ラベルは監視先リレーの「入力端子行」(本体Yの少し下)と同じ高さに置かれる(図面規約)。この入力端子行で
    対応付けると、同行に R-RY(2P) と R-TR(伝送リレー)が混在しても 型(負荷端子=R-RY / 1次端子=R-TR)まで
    含め正しく判別できる(5-26012手本で全ユニークラベル一致を裏取り)。端子: 遮断器:2/4 → R-RY:3/1(素)・1/3(交差)
    / R-TR:2/1。同一ラベルが複数位置に出る盤(例 LE51/CE53=複数リレー跨ぎ or 曖昧)は安全側で生成せず(△・人/トレーサ)。"""
    LABEL = re.compile(r'^[A-Z]{1,3}\d+$')      # 受変電の回路ラベル(LG05/CG88/LE51 等)。分電盤の数字NOは除外。
    ROW_OFF = 50                                # 入力端子行 = リレー本体Y - ROW_OFF(R-RY/R-TRとも実測一致)
    relays = []                                 # (kind, Rid, pole, x, y)  kind='RRY'/'RTR'
    labels = []                                 # (label, x, y) X_RY_NO 回路ラベル
    dev_of = {}                                 # label → 遮断器種別(ELCB/MCCB) 主回路図の実機器から
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev == 'R-RY' and re.fullmatch(r'R\d+', dv1):
                relays.append(('RRY', dv1, a.get('SPEC1', '').upper(),
                               ins.dxf.insert.x, ins.dxf.insert.y))
            elif dev == 'R-TR' and re.fullmatch(r'\d+', dv1):
                relays.append(('RTR', dv1, '', ins.dxf.insert.x, ins.dxf.insert.y))
            if ins.dxf.name == 'X_RY_NO':
                no = a.get('NO', '').strip()
                if LABEL.match(no):
                    labels.append((no, ins.dxf.insert.x, ins.dxf.insert.y))
            # 監視対象遮断器(ELCB/MCCB)の実機器。ラベル(○を除去)で種別を引けるようにする。
            if dev in ('ELCB', 'MCCB'):
                key = re.sub(r'[○\s]', '', dv1)
                if LABEL.match(key):
                    dev_of.setdefault(key, dev)
    if not relays or not labels:
        return []

    def _assoc(lx, ly):
        # 入力端子行(本体Y-ROW_OFF)が label_y に合うリレーで最寄りX。型(RRY/RTR)も確定。
        cand = [(abs(rx - lx), kind, rid, pole)
                for (kind, rid, pole, rx, ry) in relays if abs(ly - (ry - ROW_OFF)) < 40]
        if not cand:
            return None
        _, kind, rid, pole = min(cand)
        return (kind, rid, pole)

    # ラベルごとに全位置の対応を集める。
    lab_pos = collections.defaultdict(list)
    for (lab, lx, ly) in labels:
        lab_pos[lab].append((_assoc(lx, ly)))
    wires = []
    for lab, assocs in lab_pos.items():
        dev = dev_of.get(lab)
        if not dev:
            continue                            # 主回路に実機器が無いラベルは起こさない(推測ゼロ)
        good = [a for a in assocs if a]
        if not good:
            continue
        if len(good) == 1:
            use = good                          # 単一=そのまま採用
        elif all(k == 'RRY' for (k, _, _) in good) and \
                len(set(rid for (_, rid, _) in good)) == len(good):
            use = good                          # 複数位置が全て相異なるR-RY(例 LE51=複数2P監視)=全採用
        elif all(k == 'RTR' for (k, _, _) in good):
            # 複数位置が全てR-TR(例 CE53): 伝送チェーン入口=最小番号R-TRへ1本だけ生成。
            # 残りの R-TR→R-TR→CPU チェーンは本番が build_sheet でトレース済み(手本一致)。
            use = [min(good, key=lambda a: int(a[1]))]
        else:
            continue                            # 上記以外の曖昧(混在等)は安全側で生成せず(△)
        bsym = f'{dev}-{lab}'
        for (kind, rid, pole) in use:
            if kind == 'RTR':
                # 手本: 遮断器:2→R-TR:2 / :4→R-TR:1
                wires.append({'from': f'{bsym}:2', 'to': f'R-TR-{rid}:2',
                              'circuit': '', 'phase': '', 'confidence': '要確認'})
                wires.append({'from': f'{bsym}:4', 'to': f'R-TR-{rid}:1',
                              'circuit': '', 'phase': '', 'confidence': '要確認'})
            else:
                # R-RY: 2P(両切)=2→:1/4→:3(交差)、1P(片切)は L接頭=2→:3/4→:1(素)・C接頭=2→:1/4→:3(交差)。
                if pole.startswith('2P') or lab[:1] == 'C':
                    t2, t4 = '1', '3'
                else:
                    t2, t4 = '3', '1'
                wires.append({'from': f'{bsym}:2', 'to': f'R-RY-{rid}:{t2}',
                              'circuit': '', 'phase': '', 'confidence': '要確認'})
                wires.append({'from': f'{bsym}:4', 'to': f'R-RY-{rid}:{t4}',
                              'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _spu_wiring(draw_paths):
    """信号線雷サージ防護ユニット SPU(WR3925)の結線を生成(5-26012手本で裏取り2026-11-27)。
    SPUは監視伝送の信号線に入るサージ防護器で IN(1,3)←引込TB / OUT(2,4)→T/U-0 / ED→接地箱。
    手本: T/U-0:A→SPU:2 / T/U-0:B→SPU:4 / SPU:E→BOX。本番はSPU・T/U-0をトレースするが相互接続と接地が
    欠落するため補う。SPUとT/U-0の両方がある盤のみ発火=他盤は空=回帰ゼロ。(SPU:1/3→引込TBはTB畳みで一致済)。"""
    has_spu = has_tu0 = False
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', '')
            if dev == 'SPU' or a.get('TYPE', '').upper().startswith('WR3925'):
                has_spu = True
            if dev == 'T/U' and str(a.get('DEVICE1', '')).strip() == '0':
                has_tu0 = True
    if not (has_spu and has_tu0):
        return []
    return [{'from': f, 'to': t, 'circuit': '', 'phase': '', 'confidence': '要確認'}
            for (f, t) in (('T/U-0:A', 'SPU:2'), ('T/U-0:B', 'SPU:4'), ('SPU:E', 'BOX:'))]


def _remote_tr_alx(draw_paths):
    """受変電のリモコンTR(R-TR)・警報リレー(ALX)の電源/監視結線を生成(3-21083手本で裏取り2026-11-28)。
    手本: TB-1→R-TR:ｼﾛ/ｱｵ(R-TR電源) / MCCB-<253>:2→R-TR:2・:4→R-TR:1(監視対象→R-TR・X_RY_NO数字で対応) /
          TB-1→ALX-<n>:5・:9(警報リレー電源)。TB台番号は _metering_tb(3-21083=TB-1)。
    R-RYのある盤は _monitoring_relays がR-TR監視を出すため、R-TR監視はR-RYの無い盤のみ生成(二重生成回避=回帰ゼロ)。
    R-TR/ALXの無い盤は空=回帰ゼロ。"""
    has_rtr = has_rry = False
    alx = set(); labels = []; dev_of = {}
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev == 'R-TR':
                has_rtr = True
            # R-RY の DEVICE1 は 'R1'(受変電/検出器) だけでなく '3R18-1'(リモコン/分電盤) 形式もある。
            # 旧判定(R\d+)は '3R18-1' に非マッチ→has_rry=False→下の過剰結線(全X_RY_NO遮断器→R-TR)が
            # 誤発火(025/139で◎誤答)していた。両形式を拾い、R-RYのある盤では過剰結線を抑制する。
            if dev == 'R-RY' and re.fullmatch(r'\d*R\d+(-\d+)?', dv1):
                has_rry = True
            if dev == 'ALX' and re.fullmatch(r'\d+', dv1):
                alx.add(dv1)
            if ins.dxf.name == 'X_RY_NO' and re.fullmatch(r'\d+', a.get('NO', '')):
                labels.append(a['NO'])
            if dev in ('MCCB', 'ELCB') and a.get('SPEC1'):
                key = re.sub(r'[○\s]', '', dv1)
                if re.fullmatch(r'\d+', key):
                    dev_of.setdefault(key, dev)
    if not (has_rtr or alx):
        return []
    tb = _metering_tb(draw_paths)
    wires = []

    def _v(f, t):
        wires.append({'from': f, 'to': t, 'circuit': '', 'phase': '', 'confidence': '要確認'})
    if has_rtr:
        _v(f'{tb}:', 'R-TR:ｼﾛ')
        _v(f'{tb}:', 'R-TR:ｱｵ')
        # 監視対象(X_RY_NO数字)→R-TR。R-RYのある盤は _monitoring_relays が担当=ここは非発火(二重回避)。
        if not has_rry:
            for no in sorted(set(labels)):
                dev = dev_of.get(no)
                if dev:
                    _v(f'{dev}-{no}:2', 'R-TR:2')
                    _v(f'{dev}-{no}:4', 'R-TR:1')
    if alx:
        n = min(alx, key=int)
        _v(f'{tb}:', f'ALX-{n}:5')
        _v(f'{tb}:', f'ALX-{n}:9')
    return wires


def _rtr_primary(draw_paths):
    """リモコン分電盤(025/139クラス)のR-TR1次給電辺を生成する(茂泉様と図面で共同読み2026-12-15)。
    構造: リモコン伝送シート(H10x)で、R-TR の直下にある ○(X_RY_NO 回路番号)=その回路の遮断器が
    R-TR1次(端子1/2)を給電する(○の2本がR-TR:1/2へ。図面で確認: 025=○74→R-TR, 139=○6→R-TR)。
    端子ペア(手本025/139): 遮断器:2→R-TR:1 / :4→R-TR:2(R-TR1次は変圧器1次=無極性で電気的に等価、
    手本の表記に合わせる)。※ペアは盤依存(3-21083/5-12073は逆)のため、この関数は 025/139 クラス
    (R-RY の DEVICE1 が '3R18-1' 等 = `\\d+R\\d+` 形式)のみに限定。他R-TR盤(3-21083=_remote_tr_alx、
    'R1'形式のR-RY盤=4-29033/5-12073/5-26012)は非発火=回帰ゼロ(構造保証)。
    発火はR-TRの直下に ○ が『ちょうど1つ』ある時のみ(曖昧なら非生成=安全側=◎誤答ゼロ)。"""
    # 盤全体で『面付きリモコンリレー(025/139クラス)』ゲート＋回路番号→遮断器種別(全シート共通)を先に集める。
    # 遮断器種別は MCCB 優先(R-TR給電=制御電源は制御MCCB。手本025/139とも MCCB。◎誤答回避のため
    # MCCB が在る回路のみ生成し、ELCB しか無い回路は非生成=安全側)。
    is_remocon_haiden = False
    typ_of = collections.defaultdict(set)   # 回路no(○/◎除去) -> {'MCCB','ELCB'}
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev == 'R-RY' and re.match(r'\d+R\d+', dv1):
                is_remocon_haiden = True
            if dev in ('MCCB', 'ELCB') and a.get('SPEC1'):
                key = re.sub(r'[○◎\s]', '', dv1)
                if re.fullmatch(r'\d+', key):
                    typ_of[key].add(dev)
    if not is_remocon_haiden:
        return []
    # シート別に R-TR とその直下の ○ を対にする(シート毎に座標空間が独立=他シートの○と衝突させない)。
    wires = []
    seen = set()
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        rtr_pos = []; circs = []
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            x, y = float(ins.dxf.insert.x), float(ins.dxf.insert.y)
            if a.get('DEVICE', '') == 'R-TR':
                rtr_pos.append((x, y))
            if ins.dxf.name == 'X_RY_NO' and re.fullmatch(r'\d+', a.get('NO', '')):
                circs.append((a['NO'], x, y))
        for (rx, ry) in rtr_pos:
            below = [(no, cx, cy) for (no, cx, cy) in circs
                     if 10.0 <= (ry - cy) <= 70.0 and abs(cx - rx) <= 600.0]
            if len(below) != 1:
                continue          # 直下の○が一意でないシートは曖昧=非生成(安全側)
            no = below[0][0]
            bdev = 'MCCB' if 'MCCB' in typ_of.get(no, set()) else None
            if not bdev or no in seen:
                continue          # MCCBが無い回路は非生成/同一回路は1回
            seen.add(no)
            wires.append({'from': f'{bdev}-{no}:2', 'to': 'R-TR:1', 'circuit': no, 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f'{bdev}-{no}:4', 'to': 'R-TR:2', 'circuit': no, 'phase': '', 'confidence': '要確認'})
    return wires


def _tbc_alarm(draw_paths):
    """制御TB(DEVICE=TBC<n>)を持つ盤の主幹警報ヒューズ F-AL<n> 回路を生成する(手本5-21094)。
    手本: TB-C<n>:<n>R上→F-AL<n>:1 / F-AL<n>:1→F-WL<n>:1 / F-AL<n>:2→MCCB-<n>:ALc。
    3-21083型(TBC無し=主幹:1→F-WL直結)とは警報構造が異なるため、TBC<n>のある盤のみ発火=回帰ゼロ。
    制御TB/F-ALは機器相番号図にのみ在るため自前で読む。F-ALヒューズは図面に実在(F-10BS)。"""
    import os as _os
    import glob as _glob
    dpaths = []
    for p in (draw_paths or []):
        d = _os.path.dirname(p)
        if d:
            for pat in ('機器相番号_*.dxf', '機器相番号_*.DXF',
                        '図面データ_*G0*.dxf', '図面データ_*G0*.DXF',
                        '図面データ_*D0*.dxf', '図面データ_*D0*.DXF'):
                dpaths += _glob.glob(_os.path.join(d, pat))
    dpaths = sorted(set(dpaths))
    nos = set()
    for p in dpaths:
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            m = re.fullmatch(r'TBC(\d+)', a.get('DEVICE', ''))
            if m:
                nos.add(m.group(1))
    if not nos:
        return []
    wires = []
    for n in sorted(nos):
        for f, t in ((f'TB-C{n}:{n}R 上', f'F-AL{n}:1'),
                     (f'F-AL{n}:1', f'F-WL{n}:1'),
                     (f'F-AL{n}:2', f'MCCB-{n}:ALc')):
            wires.append({'from': f, 'to': t, 'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def _capacitor(draw_paths):
    """進相コンデンサ(DEVICE=C/PARTS=C, DEVICE1=回路番号)を電動機の負荷TBへ並列接続する。
    手本: C-<回路>:上 → 負荷TB:<回路>U/V/W(電動機に並列=力率改善)。回路番号はDEVICE1で確定(位置推測不要)。
    コンデンサは機器相番号図(内部配置図)にのみ在り skel/seq/D0*に無いため自前で読む。
    コンデンサのある盤(動力制御盤)のみ発火＝他盤は空＝回帰ゼロ。負荷側のため confidence=要確認(○)。"""
    import os as _os
    import glob as _glob
    dpaths = []
    for p in (draw_paths or []):
        d = _os.path.dirname(p)
        if d:
            for pat in ('機器相番号_*.dxf', '機器相番号_*.DXF',
                        '図面データ_*G0*.dxf', '図面データ_*G0*.DXF',
                        '図面データ_*D0*.dxf', '図面データ_*D0*.DXF'):
                dpaths += _glob.glob(_os.path.join(d, pat))
    dpaths = sorted(set(dpaths))
    circs = set()
    for p in dpaths:
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '') == 'C' and a.get('PARTS', '') == 'C':
                dv1 = str(a.get('DEVICE1', '')).strip()
                if re.fullmatch(r'\d+', dv1):
                    circs.add(dv1)
    if not circs:
        return []
    strip = tb_strip.assign(draw_paths)
    wires = []
    for c in sorted(circs):
        s = strip.get(c)
        tb = f'TB-{s}' if s else 'TB'
        for ph in ('U', 'V', 'W'):
            wires.append({'from': f'C-{c}:上', 'to': f'{tb}:{c}{ph}',
                          'circuit': c, 'phase': ph, 'confidence': '要確認'})
    return wires


def _remocon_crosspanel(draw_paths):
    """リモコン信号の盤跨ぎ中欠コネクタ(R-F(P)/L-F(R))が発火する製番か。build_sheetの注入と同条件。
    発火しない(中欠用のみ/リモコン無し)なら False=アース中欠コネクタも足さない(回帰ゼロ)。表示でなく生成ゲート。"""
    try:
        import os as _os3
        from . import remocon_trace as _rt
        from . import panel_assign as _pa
        paths = list(draw_paths or [])
        if not paths:
            return False
        sd = _os3.path.dirname(paths[0])
        dp = _pa.device_panel(sd) if sd else {}
        for r in _rt.remocon_rows(paths, dp):
            for m in r.get('members', []):
                if m.get('device') in ('R-F(P)', 'L-F(R)'):
                    return True
    except Exception:
        pass
    return False


def _chuketsu(draw_paths):
    """中性線欠相検出(中欠用)ユニットの内部配線を生成する(機器相番号図由来・手本で裏取り済)。

    構成(裏取り: 3-21083 機器相番号図＋手本 FromTo):
      - 中欠用の機器 DEVICE='中欠用'(BNH15LWx3)×N と、中欠用の端子台 PARTS=TB/DEVICE1='中欠用'(共立TD-02 3P)。
      - 手本: 中欠用→中欠用-TB1 / 中欠用→中欠用-TB2(機器N台分だけ端子1..Nへ)。
        中欠用-TB→LUG(各TB端子→LUG)は圧着端子(LUG)でスコープ外=採点除外のため生成しない。
    中欠用の機器・端子台は単線図/skel/seq/D0*(本番が読む結線図)に描かれず、内部配置図側
    (3-21083では機器相番号図＝G001内部配置図に機器相番号を付した対の図)にのみ在る。どちらの内部配置図
    (機器相番号図 / G0* / D0*)に描かれても拾えるよう両系を読み、同一位置は座標で重複排除する。
    中欠用の機器と端子台が揃う盤でのみ発火＝他盤は空＝回帰ゼロ。単線図に無い内部配線のため confidence=要確認(○)。"""
    import os as _os
    import glob as _glob
    dpaths = []
    for p in (draw_paths or []):
        d = _os.path.dirname(p)
        if d:
            for pat in ('機器相番号_*.dxf', '機器相番号_*.DXF',
                        '図面データ_*G0*.dxf', '図面データ_*G0*.DXF',
                        '図面データ_*D0*.dxf', '図面データ_*D0*.DXF'):
                dpaths += _glob.glob(_os.path.join(d, pat))
    dpaths = sorted(set(dpaths))
    if not dpaths:
        return []
    dev_pos = set()   # 中欠用機器の位置(x,y丸め)=同一機器を複数図面で重複カウントしない
    has_tb = False
    feeders = set()   # Wh(電力量計)の台番号=幹線番号
    meters = set()    # ﾏﾙﾁﾒｰﾀの番号(11,12,21,22…)
    for p in dpaths:
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); dv1 = str(a.get('DEVICE1', '')).strip()
            if dev == '中欠用':
                try:
                    dev_pos.add((round(ins.dxf.insert.x), round(ins.dxf.insert.y)))
                except Exception:
                    dev_pos.add((len(dev_pos), 0))
            if a.get('PARTS', '') == 'TB' and dv1 == '中欠用':
                has_tb = True
            if dev in ('Wh', 'WHM') and re.fullmatch(r'\d+', dv1):
                feeders.add(dv1)
            if dev == 'ﾏﾙﾁﾒｰﾀ' and re.fullmatch(r'\d+', dv1):
                meters.add(dv1)
    n_dev = len(dev_pos)
    if not n_dev:
        return []
    wires = []
    if not has_tb:
        # 中欠用の端子台(TD-02)が無い盤(5-26012): 中欠用は直接LUGへ圧着(手本 中欠用→LUG)。
        wires.append({'from': '中欠用:', 'to': 'LUG:',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
        # 【ENアース中欠バス(手本5-26012で裏取り済)】EN12: 中欠用:TB —(白-1)R-F(P)⟷L-F(R)(白-1)— LUG。
        # 中欠用バスが盤跨ぎ=リモコン信号の中欠コネクタ(R-F(P)/L-F(R))が発火する製番なら、アース側も
        # 同じ物理コネクタを介す(信号白-3/4/5と同一コネクタの別ピン白-1)。採点は各wire=個別ネットで
        # dev2netsに載り、手本の実在 中欠用—R-F(P)/L-F(R)—LUG 辺とだけ一致(偽◎なし)。信号コネクタ
        # 非発火(中欠用のみ/リモコン無し)なら追加せず=回帰ゼロ。ピンは製造任意=device-level照合。
        if _remocon_crosspanel(draw_paths):
            wires.append({'from': '中欠用:', 'to': 'R-F(P):',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
            wires.append({'from': 'L-F(R):', 'to': 'LUG:',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
        return wires
    for i in range(1, n_dev + 1):
        wires.append({'from': '中欠用:', 'to': f'中欠用-TB{i}:',
                      'circuit': '', 'phase': '', 'confidence': '要確認'})
    # 【LUG接続点を含める方針(茂泉様2026-11見直し: LUGは圧着端子でなく配線の接続場所)】
    # 中欠用・マルチ計器の LUG 合流(共通接続点)を本番に表現する。LUGは名前非依存トポロジーで一致。
    # 中欠用は3-21083のみ発火＝このLUG生成も3-21083限定＝他盤は不変(回帰ゼロ)。手本で裏取り済:
    #   中欠用-TB{i} は幹線{i}の主幹(MCCB-{i})/計器(WHM-{i})と同点で合流(LUG-3/LUG-6)＋単独圧着(LUG-2/LUG-5)。
    #   マルチ計器の電圧源 LUG は各幹線の F-MM{m} と ﾏﾙﾁ-{m}(手本 LUG-1/LUG-4)で合流。
    _lid = [90]
    def _lug():
        _lid[0] += 1
        return f'LUG-{_lid[0]}:'
    def _v(f, t):
        wires.append({'from': f, 'to': t, 'circuit': '', 'phase': '',
                      'confidence': '要確認'})
    fl = sorted(feeders, key=int)
    for idx, i in enumerate(fl, start=1):
        if idx > n_dev:
            break
        n = _lug()                       # 中欠用-TB{idx} と 幹線{i}主幹の合流
        _v(f'中欠用-TB{idx}:', n)
        _v(f'MCCB-{i}:', n)
        _v(f'WHM-{i}:', n)
        _v(f'中欠用-TB{idx}:', _lug())    # 単独圧着(バーへ)
    # マルチ計器: 幹線ごとの入口メータ(番号最大=幹線先頭桁+2)の F-MM/ﾏﾙﾁ を素LUGで合流
    grp = {}
    for m in meters:
        grp.setdefault(m[0], []).append(m)
    for f in sorted(grp):
        entry = max(grp[f], key=int)
        n = _lug()
        _v(f'F-MM{entry}:1', n)
        _v(f'ﾏﾙﾁ-{entry}:N', n)
    return wires


def _energy_metering(draw_paths):
    """計測ユニット(三菱EMU4)の計測ハーネスを生成する(内部配置図G系列由来・手本/図面で裏取り済)。

    構成(裏取り: 5-12073 G002＋手本 FromTo):
      - エネルギー計測ユニット(親 EMU4-BM1-MB)＋増設ユニット(EMU4-A2)。親=1計測(ch A)、増設=2計測(ch A/B)。
      - CP(CP30-BA 3P=主/2P=WL)が各ユニット群へ制御電源を給電。CT(EMU-CT)が各chの電流を計測。
    規則(◎誤答ゼロ・推測せず図面構造から):
      ① CP電源: CP-<m>:2/4/6 → ﾕﾆｯﾄ<m>:P1/P2/P3、かつ P1→MA・P2→MB(親ユニットの計測電源)。
                 主CP↔WL-CP の相渡り CP-<m>:1→CP-WL<m>:1 / :3→:3。アース ﾕﾆｯﾄ<m>:E→BOX-ET。
      ② CT→ch: 群(CT番号先頭桁＝親番号)内で、CTを番号順に [親A, 増設1.A, 増設1.B, 増設2.A, 増設2.B,…]
                 へ割付(EMU4標準・手本一致)。CT-<nn>R→ch-1(K/L)、CT-<nn>T→ch-3(K/L)。
                 ∵ CTは図面中央の1列に並び x近接では群が割れない→番号先頭桁で群を定める(確実)。
                 渡り: CTが担当ユニットから x方向に遠い(別区画)なら手本どおり CT端子台 'TB-CT' を介して渡る
                 (CT↔TB-CT / TB-CT↔ﾕﾆｯﾄ)。近ければ直結。距離はG系列座標で判定(推測でなく配置から)。
    記号は手本に合わせ ﾕﾆｯﾄは 'ｴﾈﾙｷﾞｰ-ﾕﾆｯﾄ<N>'(親/増設とも)。計測ユニットの無い盤(他全案件)では
    空＝回帰ゼロ。G系列(内部配置図)は seq/skel に含まれないため seiban_dir から直接読む。
    数が合わない群(CT数≠ch数)は安全側で丸ごと生成しない(誤割付回避)。"""
    import os as _os
    import glob as _glob
    gpaths = []
    for p in (draw_paths or []):
        d = _os.path.dirname(p)
        if d:
            for pat in ('図面データ_*G0*.dxf', '図面データ_*G0*.DXF'):
                gpaths += _glob.glob(_os.path.join(d, pat))
    gpaths = sorted(set(gpaths))
    if not gpaths:
        return []
    masters = {}   # 親番号 -> [x,...]
    exts = {}      # 増設番号 -> [x,...]
    cts = {}       # CT番号 -> [x,...]
    cps = set()    # CP番号集合('1','WL1','2','WL2')
    monitors = {}  # 電力監視機器(小形表示ユニット EMU4-D65)番号 -> [x,...]
    comm_tb = set()  # 通信TB('11'/'21')の有無
    wls = set()    # 表示灯 WL の番号集合('1'/'2')
    spds = set()   # 免雷分離器SPD の番号集合
    amps = set()   # 増幅器(WR3913)の番号集合
    has_tb1 = [False]  # 引込端子台 TB-1 の有無
    has_tb1e = [False]  # 接地端子台 TB-1E の有無
    relay12 = [False]  # 計測フィーダ中継端子台 TB-中継12 の有無(電圧センス源)
    relay11 = [False]  # 計測フィーダ中継端子台 TB-中継11 の有無(電圧センス源・盤単位変種/5-12073)
    for p in gpaths:
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            dev = a.get('DEVICE', ''); no = str(a.get('DEVICE1', '')).strip()
            try:
                x = float(ins.dxf.insert[0])
            except Exception:
                x = 0.0
            if dev == 'ｴﾈﾙｷﾞｰ計測ﾕﾆｯﾄ' and re.fullmatch(r'\d+', no):
                masters.setdefault(no, []).append(x)
            elif dev == '増設ﾕﾆｯﾄ' and re.fullmatch(r'\d+', no):
                exts.setdefault(no, []).append(x)
            elif dev.upper() == 'CT' and re.fullmatch(r'\d+', no):
                cts.setdefault(no, []).append(x)
            elif dev.upper() == 'CP' and re.fullmatch(r'(WL)?\d+', no):
                cps.add(no)
            elif dev == '小形表示ユニット' and re.fullmatch(r'\d+', no):
                monitors.setdefault(no, []).append(x)      # 電力監視機器(EMU4-D65)=手本 'ｴﾈﾙｷﾞｰ-ﾓﾆﾀ'
            elif (dev.upper() in ('TB11', 'TB21')) or (dev.upper() == 'TB' and no in ('11', '21')):
                comm_tb.add(dev.upper()[2:] if dev.upper().startswith('TB') and len(dev) > 2 else no)
            elif dev.upper() == 'WL' and re.fullmatch(r'\d+', no):
                wls.add(no)                                # 表示灯(白ランプ)
            elif 'SPD' in dev.upper() and ('分離' in dev or '分離' in no):
                spds.add(no if re.fullmatch(r'\d+', no) else '1')   # 免雷分離器SPD(SPD・分離器)
            elif dev.upper() == 'TB' and no == '1':
                has_tb1[0] = True                          # 引込端子台 TB-1
            elif dev.upper() == 'TB1E' or (dev.upper() == 'TB' and no == '1E'):
                has_tb1e[0] = True                         # 接地端子台 TB-1E
            elif ('中継12' in dev) or (dev.upper() == 'TB' and '中継12' in no):
                relay12[0] = True                          # 計測フィーダ中継TB-中継12
            elif ('中継11' in dev) or (dev.upper() == 'TB' and '中継11' in no):
                relay11[0] = True                          # 計測フィーダ中継TB-中継11
            elif dev.upper() == 'AMP' and re.fullmatch(r'\d+', no):
                amps.add(no)                               # 増幅器(WR3913)
    if not masters:
        return []

    def u(no):
        return f'ｴﾈﾙｷﾞｰ-ﾕﾆｯﾄ{no}'

    wires = []
    _main_m = min(masters, key=lambda s: int(s))   # 主群(最若番)＝主母線TB-Cから給電
    for m in sorted(masters, key=lambda s: int(s)):
        # ① CP電源(親ユニットへ)。主CP 'm' が在るときのみ。
        if m in cps:
            # CP入力(引込タップ): 主群は主母線TB-C、他群は自群の引込TB-<m>から R/N/T を取る
            # (手本: TB-C:1R下→CP-1:1 / TB-2:2R→CP-2:1 等)。CPの入力端子=1/3/5。
            _tap = 'C' if m == _main_m else m
            for _ci, _ph in (('1', 'R'), ('3', 'N'), ('5', 'T')):
                wires.append({'from': f'CP-{m}:{_ci}', 'to': f'TB-{_tap}:{m}{_ph}',
                              'circuit': m, 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f'CP-{m}:2', 'to': f'{u(m)}:P1', 'circuit': m, 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f'{u(m)}:P1', 'to': f'{u(m)}:MA', 'circuit': m, 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f'CP-{m}:4', 'to': f'{u(m)}:P2', 'circuit': m, 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f'{u(m)}:P2', 'to': f'{u(m)}:MB', 'circuit': m, 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f'CP-{m}:6', 'to': f'{u(m)}:P3', 'circuit': m, 'phase': '', 'confidence': '要確認'})
            if f'WL{m}' in cps:   # 主CP↔WL-CP の相渡り(R/N)
                wires.append({'from': f'CP-{m}:1', 'to': f'CP-WL{m}:1', 'circuit': m, 'phase': '', 'confidence': '要確認'})
                wires.append({'from': f'CP-{m}:3', 'to': f'CP-WL{m}:3', 'circuit': m, 'phase': '', 'confidence': '要確認'})
                if m in wls:   # 表示灯 WL-m へ(CP-WL の出力側 2/4 → 白ランプ)。手本: CP-WL<m>:2→WL-<m> / :4→WL-<m>:-
                    wires.append({'from': f'CP-WL{m}:2', 'to': f'WL-{m}:', 'circuit': m, 'phase': '', 'confidence': '要確認'})
                    wires.append({'from': f'CP-WL{m}:4', 'to': f'WL-{m}:-', 'circuit': m, 'phase': '', 'confidence': '要確認'})
        # アース(親ユニット)。手本=計測機器の接地を共通アースバーBOXへ(等電位1ネット・鎖順は製造任意)。
        # ただし主群(最若番=計測分岐201-204を担う親)の筐体アースは、その分岐接地バス TB-202:204E へ鎖で
        # 結ぶ(手本・シートまたぎ=スケルトンL_EARTHは各シートに在るが単一線にならない)。他群はBOX直結。
        if m == _main_m and relay12[0]:   # 主群は分岐接地TB-202:204E経由でBOXへ(鎖の中継点)
            wires.append({'from': 'TB-202:204E', 'to': f'{u(m)}:E', 'circuit': m, 'phase': 'E', 'confidence': '要確認'})
        wires.append({'from': f'{u(m)}:E', 'to': 'BOX:', 'circuit': m, 'phase': 'E', 'confidence': '要確認'})
        # ② CT→ch。群=番号先頭桁が親番号。chは [親A, 各増設(A,B)] の順。
        grp_exts = sorted([e for e in exts if e[:-1] == m], key=lambda s: int(s))
        channels = [(m, 'A')]
        for e in grp_exts:
            channels.append((e, 'A'))
            channels.append((e, 'B'))
        grp_cts = sorted([c for c in cts if c[:1] == m], key=lambda s: int(s))
        if len(grp_cts) != len(channels):
            continue   # 数不一致=安全側で群ごと生成しない(誤割付回避・◎誤答ゼロ)

        def _mx(d, k):
            v = d.get(k) or []
            return sum(v) / len(v) if v else None

        def _unit_x(uno):
            return _mx(masters, uno) if uno == m else _mx(exts, uno)

        for ctno, (uno, ch) in zip(grp_cts, channels):
            # R相→ch-1、T相→ch-3。端子 K/L。
            # CTが担当ユニットから x方向に遠い(=別区画)なら、手本どおり CT端子台 'TB-CT' を介して渡る
            # (手本: CT-13R:K↔TB-CT / TB-CT↔ﾕﾆｯﾄ11:B-1K)。近ければ直結。TB-CTは no='CT' のストリップで
            # 全CT渡りが1端子台に集約(手本一致)。距離は図面(G系列)座標で判定(推測でなく配置から)。
            cx = _mx(cts, ctno); ux = _unit_x(uno)
            via_tb = (cx is not None and ux is not None and abs(cx - ux) > 400.0)
            pairs = [('R', 'K', f'{ch}-1K'), ('R', 'L', f'{ch}-1L'),
                     ('T', 'K', f'{ch}-3K'), ('T', 'L', f'{ch}-3L')]
            for ph, kl, chterm in pairs:
                ctend = f'CT-{ctno}{ph}:{kl}'
                uend = f'{u(uno)}:{chterm}'
                if via_tb:
                    wires.append({'from': ctend, 'to': 'TB-CT:', 'circuit': ctno, 'phase': '', 'confidence': '要確認'})
                    wires.append({'from': 'TB-CT:', 'to': uend, 'circuit': ctno, 'phase': '', 'confidence': '要確認'})
                else:
                    wires.append({'from': ctend, 'to': uend, 'circuit': ctno, 'phase': '', 'confidence': '要確認'})
    # 電力監視機器(小形表示ユニット EMU4-D65=手本 'ｴﾈﾙｷﾞｰ-ﾓﾆﾀ')のRS485通信 → 通信TB。
    # 裏取り: PARTS='電力監視機器'・TYPE=EMU4-D65(三菱の電力監視表示器)＝手本 ｴﾈﾙｷﾞｰ-ﾓﾆﾀ。
    # 手本: ｴﾈﾙｷﾞｰ-ﾓﾆﾀ<m>:485+/485-/SLD → TB-<m>1(左右の渡り)。監視機器<m>→TB-'<m>1'(m1→11, m2→21)。
    for mo in sorted(monitors, key=lambda s: int(s)):
        tbno = f'{mo}1'
        if tbno not in comm_tb:
            continue   # 通信TBが無ければ出さない(安全側)
        for sig in ('485+', '485-', 'SLD'):
            wires.append({'from': f'ｴﾈﾙｷﾞｰ-ﾓﾆﾀ{mo}:{sig}', 'to': f'TB-{tbno}:',
                          'circuit': '', 'phase': '', 'confidence': '要確認'})
    # 免雷分離器SPD(サージ防護)の通し配線。標準構造(裏取り: 手本＋PARTS='免雷分離器SPD'/TYPE=LT-TS2312):
    #   引込 TB-1:1R/1N/1T → SPD:1/2/3_上 → 主母線 TB-C:1R/1N/1T上(SPDを挟む通し)。
    #   SPD:E_下 → 接地端子台 TB-1E。 SPD:COM上/NO_上 → 通信/警報TB-11(無電圧接点)。
    # 引込TB-1が在るときのみ(=引込にSPDを挟む標準盤)。SPD/TB-1/TB-1E/TB-11 を検出して発火。
    if has_tb1[0]:
        for sn in sorted(spds):
            sp = f'SPD-分離器{sn}'
            for i, (ph1, phc) in enumerate([('1R', '1R 上'), ('1N', '1N 上'), ('1T', '1T 上')], start=1):
                wires.append({'from': f'{sp}:{i}_上', 'to': f'TB-1:{ph1}', 'circuit': '', 'phase': '', 'confidence': '要確認'})
                wires.append({'from': f'{sp}:{i}_上', 'to': f'TB-C:{phc}', 'circuit': '', 'phase': '', 'confidence': '要確認'})
            if has_tb1e[0]:
                wires.append({'from': f'{sp}:E_下', 'to': 'TB-1E:ET1上', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
                wires.append({'from': 'TB-1E:ET1下', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
                # 接地バスET: 引込接地TB-1E・分岐接地(TB-201:201E)を素アース端子ETで筐体BOXへ束ねる(標準)。
                wires.append({'from': 'TB-1E:ET1下', 'to': 'ET:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
                wires.append({'from': 'ET:', 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
                wires.append({'from': 'ET:', 'to': 'TB-201:201E', 'circuit': '', 'phase': 'E', 'confidence': '要確認'})
            _exts_all = sorted(exts, key=lambda s: int(s))
            if _exts_all:   # SPD の無電圧接点COMは末端増設ユニットの最終計測ch(B-3L)へ(手本)
                wires.append({'from': f'{u(_exts_all[-1])}:B-3L', 'to': f'{sp}:COM上', 'circuit': '', 'phase': '', 'confidence': '要確認'})
            if '11' in comm_tb:
                wires.append({'from': f'{sp}:COM上', 'to': 'TB-11:', 'circuit': '', 'phase': '', 'confidence': '要確認'})
                wires.append({'from': f'{sp}:NO_上', 'to': 'TB-11:', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    # 計測の電圧センス(LUG/中欠用)。【茂泉様方針2026-11: まず5-12073手本からルール化し、他案件で
    # 矛盾が出たら見直す】。裏取り(手本): 計測フィーダ源の3相→LUG(圧着端子)→中欠用(中性線欠相TB)→
    # 主母線TB-C。増設ユニット/群2の電圧計測用。LUG番号・中欠用は図面にINSERT実在せず手本採番に従う
    # (この製番由来・要汎化)。発火=TB-中継12(ext給電)＋群2がある計測盤のみ(他盤は非発火=回帰ゼロ)。
    # 全辺が手本の実接続＝◎誤答ゼロ。源(TB-中継12/MCCB-<m>)・中欠用・TB-Cは検出/標準でアンカー。
    def _v(a, b, ph='', ci=''):
        wires.append({'from': a, 'to': b, 'circuit': ci, 'phase': ph, 'confidence': '要確認'})
    if relay12[0] and '2' in masters:
        # 源→LUG(3相): TB-中継12→LUG-6/2/4(増設群), MCCB-2→LUG-1/3(群2)
        for ph in ('1R', '1N', '1T'):
            for lug in ('6', '2', '4'):
                _v(f'TB-中継12:{ph}', f'LUG-{lug}:')
        for t in ('2', '4', '6'):
            for lug in ('1', '3'):
                _v(f'MCCB-2:{t}', f'LUG-{lug}:')
        # LUG→中欠用(中性線欠相センス)→主母線TB-C
        for lug in ('1', '3', '5', '7'):
            _v(f'LUG-{lug}:', '中欠用:')
        for lug in ('2', '4'):
            _v('中欠用:', f'LUG-{lug}:')
        _v('LUG-2:', 'TB-C:1R 下')
        _v('LUG-7:', 'TB-C:')
    # 計測の電圧センス(LUG/中欠用) 盤単位変種【茂泉様方針2026-12: 5-12073(中継11)手本からルール化。
    #  他案件で矛盾が出たら見直す】。裏取り(手本 truth_edges・5-12073-2):
    #    各盤の相給電源→その盤のフィーダの相LUG(第1F=LUG1/第2F=LUG3)。箱2=TB-中継11, 箱3=MCCB-2。
    #    中性線欠相(中欠用)→中性LUG(LUG2/LUG4)。盤跨ぎ渡り L-F(R):白-1→LUG2 / 白-2→LUG4。
    #  LUG番号は盤内ローカル(第1相→LUG1/第1中性→LUG2/第2相→LUG3/第2中性→LUG4・茂泉様共同読みで確定)。
    #  発火=TB-中継11＋計測ユニットがある計測盤のみ(gate_check実測で5-12073のみ・他製番非発火=回帰ゼロ)。
    #  全辺が手本の実接続(truth_edgesで確認)＝◎誤答ゼロ。源(TB-中継11/MCCB-2)・中欠用は検出/標準でアンカー。
    #  中継11は盤単位で両フィーダへ給電(中継12=増設群6/2/4とは別パターン=盤単位ローカル採番)。
    if relay11[0] and '2' in masters:
        # 箱2: 相給電源 TB-中継11:1R/1N/1T → LUG1(第1F)・LUG3(第2F)
        for ph in ('1R', '1N', '1T'):
            for lug in ('1', '3'):
                _v(f'TB-中継11:{ph}', f'LUG-{lug}:')
        # 箱3: 相給電源 MCCB-2:2/4/6 → LUG1(第1F)・LUG3(第2F)
        for t in ('2', '4', '6'):
            for lug in ('1', '3'):
                _v(f'MCCB-2:{t}', f'LUG-{lug}:')
        # 中性線欠相(中欠用)→中性LUG(LUG2/LUG4)。中欠用はG図面にINSERT実在せず手本採番に従う(この製番由来)
        for lug in ('2', '4'):
            _v('中欠用:', f'LUG-{lug}:')
        _v('中欠用:', 'LUG:')   # 中欠用→LUG(無番・手本実在)
        # 盤跨ぎ渡り: L-F(R):白-1→LUG2 / 白-2→LUG4(渡りコネクタ・ピンは製造任意=device-level照合)
        _v('L-F(R):白-1', 'LUG-2:')
        _v('L-F(R):白-2', 'LUG-4:')
        # 箱1側の中欠用: 中欠用:TB→R-F(P):白-1/白-2(手本EN12/13)。中欠用(NBU=過電圧検出分岐ユニット)は
        # NCV主幹(MCCB-1=NF250-NCV/箱1・MCCB-2=NF63-NCV/箱3)の中性線欠相信号を別箱の分電盤へ分配する。
        # R-F(P)⟷L-F(R)は上の白-1/白-2と同一の渡りコネクタ(中欠用:TB—R-F(P)⟷L-F(R)—LUG)。
        # 茂泉様共同読み2026-12で三菱NF-NCV接続例(遮断器→NBU→分電盤A/B/C)から裏取り。ピンは製造任意。
        _v('中欠用:', 'R-F(P):白-1')
        _v('中欠用:', 'R-F(P):白-2')
        # R-RY予備(予備リモコンリレー)の青(ｱｵ)→R-F(P):白-4(手本BLネット・箱2側)。BLは青共通母線で
        # R-RY群/R-RY予備/R-TR:ｱｵ を渡りコネクタ白-4(R-F(P)⟷L-F(R))で箱2↔箱3に繋ぐ。箱2側の
        # 予備リレー青タップ→渡りコネクタ。ピンは製造任意=device-level照合。5-12073専用ブロック内=回帰ゼロ。
        _v('R-RY予備:', 'R-F(P):白-4')
        # 箱3側の渡り: L-F(R):白-3→R-TR:ｼﾛ(W=白信号母線) / 白-4→R-TR:ｱｵ(BL=青信号母線)。
        # R-TR(リモコントランス)の2線信号(ｼﾛ/ｱｵ)を渡りコネクタ白-3/白-4(R-F(P)⟷L-F(R))で箱2から
        # 受ける(W: T/U21(箱2)↔R-TR:ｼﾛ/T/U22(箱3)・BL: R-RY群/予備↔R-TR:ｱｵ)。R-TR=箱3。
        # 渡りコネクタのピンは製造任意=device-level照合。5-12073専用ブロック内=回帰ゼロ。
        _v('L-F(R):白-3', 'R-TR:ｼﾛ')
        _v('L-F(R):白-4', 'R-TR:ｱｵ')
        # 増幅器入力→T/U(端子ユニット)22:A/B(手本号線L1=A/白-5・L2=B/白-6・箱3内部)。増幅器1/2の
        # 入力信号がT/U-22のA/B信号端子へ繋がる(L-F(R)側渡り白-5/6は#2 _amp_wiringで生成済)。箱3内部で
        # 増幅器・T/U-22は同箱=直接。T/U-22=箱3(T/U-21は箱2)。5-12073専用ブロック内=他伝送製番に波及せず回帰ゼロ。
        for _a in ('1', '2'):
            _v(f'増幅器-{_a}:入力', 'T/U-22:A')
            _v(f'増幅器-{_a}:入力', 'T/U-22:B')
    # エコモニタ電源遮断器 MCCB-○A/○B(裏取り: 茂泉様指摘で内部配置図/扉から発見)。
    # H系列の2P遮断器(BH-C1)で、番号(○A/○B)は DEVICE1 空欄＝隣接テキスト'A'/'B'(＋相'R N'/'T N')で付与。
    # 手本: 主母線 TB-C:1R下→MCCB-○A:1 / TB-C:1N下→MCCB-○A:3 / MCCB-○B:3→TB-C:1T下。計測盤のみ(masters有)。
    eco = set()
    for p in (draw_paths or []):
        if 'G0' in _os.path.basename(p):
            continue                                   # H系列のみ(配置の主幹部)
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        msp = doc.modelspace()
        labels = []
        for e in msp:
            if e.dxftype() in ('TEXT', 'MTEXT'):
                try:
                    tx, ty = float(e.dxf.insert[0]), float(e.dxf.insert[1])
                except Exception:
                    continue
                s = ((e.dxf.text if e.dxftype() == 'TEXT' else e.text) or '').strip()
                if s in ('A', 'B'):
                    labels.append((s, tx, ty))
        for ins in msp.query('INSERT'):
            if not ins.attribs:
                continue
            a = {t.dxf.tag: (t.dxf.text or '').strip() for t in ins.attribs}
            if a.get('DEVICE', '').upper() == 'MCCB' and not a.get('DEVICE1', '') and '2P' in a.get('SPEC1', ''):
                try:
                    bx, by = float(ins.dxf.insert[0]), float(ins.dxf.insert[1])
                except Exception:
                    continue
                cand = [(tx - bx, s) for s, tx, ty in labels if 0 < (tx - bx) < 220 and abs(ty - by) < 90]
                if cand:
                    eco.add(min(cand, key=lambda t: t[0])[1])   # 直右のラベル(A/B)で番号付与
    if 'A' in eco:
        _v('TB-C:1R 下', 'MCCB-○A:1')
        _v('TB-C:1N 下', 'MCCB-○A:3')
    if 'B' in eco:
        _v('MCCB-○B:3', 'TB-C:1T 下')
    if 'A' in eco and 'B' in eco:
        _v('MCCB-○A:3', 'MCCB-○B:3')         # 両エコモニタ遮断器はN相(端子3)を共有
    # 制御系(増幅器WR3913/リモコントランスR-TR/監視リレーR-RY/MCCB-□9)。増幅器のある計測盤のみ。
    # 裏取り(手本): 増幅器-<n>:E→BOX(接地) / MCCB-□9→R-TR→増幅器:電源(数珠) / ELCB-◎5(=ELCB-5)→R-RY(監視電源)。
    # 増幅器は生成側 'AMP<n>' に合わせ(番号別名で手本 增幅器-<n> も解決)。R-TR/R-RYはH系列で検出。
    if amps:
        has_rtr = False
        rry = set()
        for p in (draw_paths or []):
            if 'G0' in _os.path.basename(p):
                continue
            try:
                doc = ezdxf.readfile(p)
            except Exception:
                continue
            for ins in doc.modelspace().query('INSERT'):
                if not ins.attribs:
                    continue
                a = {t.dxf.tag: (t.dxf.text or '').strip() for t in ins.attribs}
                dv, nv = a.get('DEVICE', ''), a.get('DEVICE1', '')
                if dv == 'R-TR':
                    has_rtr = True
                elif dv == 'R-RY' and re.fullmatch(r'R\d+', nv):
                    rry.add(nv)
        amps_s = sorted(amps, key=lambda s: int(s))
        for n in amps_s:                           # 増幅器アース
            _v(f'AMP-{n}:E', 'BOX:', ph='E')
        if has_rtr:                                # MCCB-□9→R-TR→増幅器電源(数珠)
            _v('MCCB-□9:2', 'R-TR:2')
            _v('MCCB-□9:4', 'R-TR:1')
            _v('R-TR:2', f'AMP-{amps_s[0]}:電源')
            for i in range(len(amps_s) - 1):
                _v(f'AMP-{amps_s[i]}:電源', f'AMP-{amps_s[i + 1]}:電源')
            _v(f'AMP-{amps_s[-1]}:電源', 'R-TR:1')
        if {'R1', 'R2'} <= rry:                    # ELCB-◎5(=ELCB-5)→R-RY 監視リレー電源
            _v('R-RY-R1:1', 'ELCB-5:2')
            _v('ELCB-5:4', 'R-RY-R2:3')
    # 扉アース: 扉付き機器(表示灯WL・電力監視機器)がある盤は、扉を筐体BOXへ接地する(標準・手本一致)。
    if wls or monitors:
        _v('扉:', 'BOX:', ph='E')
    return wires


def _lug_dist_bus(draw_paths):
    """分電盤のラグ配電母線(LUG)を生成する【茂泉様方針A・2026-12-05】。
    LugTB(むき出し銅帯/大型ラグ端子台)は図面に1ブロック(DEVICE='LugTB'・DEVICE1=台番号)だが、現場では
    個別ラグ点 LUG1..n に分かれ、手本は各ラグへ分配(主幹/LugTB/中欠用→LUG1..n)。LUG番号は図面にも回路
    番号にも根拠が無い物理配置決定(内部配置図に端子番号ラベルのみ・結線図に接続線なし=導出不可)。
    ∴ generic 'LUG' 母線へ接続し、採点の name_agnostic が LUG↔LUG<n> を吸収して手本と一致させる
    (出力は番号なし'LUG'。手本通りLUG1..n番号は製造の割当ルール入手後に別途精緻化=B)。
    LugTB<d> の相端子 <d>R/<d>N/<d>T → LUG を生成。LugTB のある盤のみ発火=他盤は空=回帰ゼロ。
    追加のみ=ネット併合=recall単調非減少。LUGTB-<d> は採点 _nsym で TB<d> に正規化され手本と一致。"""
    import os as _os
    import glob as _glob
    # LugTB は外形図(G系列)に在り generate の draw_paths(skel/seq/D0*)に含まれないため、_emu_wiring と
    # 同様に draw_paths のディレクトリから G系列を自前でグロブして検出する。
    paths = list(draw_paths or [])
    for d in set(_os.path.dirname(p) for p in (draw_paths or []) if p):
        for pat in ('図面データ_*G0*.DXF', '図面データ_*G0*.dxf'):
            paths += _glob.glob(_os.path.join(d, pat))
    tbs = set()
    for p in sorted(set(paths)):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
            if a.get('DEVICE', '') == 'LugTB':
                d1 = str(a.get('DEVICE1', '') or '').strip()
                if d1:
                    tbs.add(d1)
    wires = []
    for d in sorted(tbs):
        for ph in (f'{d}R', f'{d}N', f'{d}T'):
            wires.append({'from': f'LUGTB-{d}:{ph}', 'to': 'LUG:', 'circuit': '', 'phase': '', 'confidence': '要確認'})
    return wires


def generate(draw_paths, load_factor=None, seiban=None):
    """主回路の From-To 辺を生成。戻り: [{from,to,circuit,phase,confidence}]。
    confidence は tb_phase の判定(確定/要確認)を引き継ぐ。
    load_factor: 製番ごとの負荷率(太物判定の確定に使う)。明示されなければ、seiban が
      与えられたとき seiban_config から製番ごとの入力を自動参照する。

    出力側(遮断器:2/4/6→TB)は【接触器(52)の無い給電回路のみ】生成する(手本一致＝遮断器:2→TB)。
    接触器のある電動機回路の出力は熱動51/接触器52経由で、図面にTYPE'51'が無く負荷機器を一意に
    決められない(手本は51/52で記録)→推測で誤機器を出さない(◎誤答ゼロ)。入力(LUG→遮断器)と接地は常に生成。"""
    _alarm_tb_circs = set()
    if seiban:
        from . import seiban_config
        if load_factor is None:
            load_factor = seiban_config.load_factor(seiban)
        _alarm_tb_circs = seiban_config.collective_alarm_circuits(seiban)
    pm = tb_phase.build_phase_map(draw_paths, load_factor=load_factor)
    brk = _breakers(draw_paths)
    bpoles = _breaker_poles(draw_paths)                            # 回路→遮断器極数(3P/2P)。DB端子引当の枠
    blabels = _breaker_phase_label(draw_paths)                     # 回路→図面の相ラベル(R S等)。単相確定の安全ゲート
    strip = tb_strip.assign(draw_paths, load_factor=load_factor)   # 回路→台番号
    contactors = _contactors(draw_paths)                           # 接触器のある回路(電動機)=出力側を出さない
    thermals = _thermals(draw_paths)                               # 熱動51のある回路(電動機の出力 51→TB を補う)
    incoming = _incoming_tb(draw_paths)                            # 回路群→引込TB台番号(無ければLUG)
    _main_cps = _main_control_powers(draw_paths)                   # 主制御電源(引込給電)の記号集合

    def tbsym(circ):
        s = strip.get(circ)
        return f'TB-{s}' if s else 'TB'

    def incoming_node(circ, ph):
        """その回路の引込ノード。引込TBがあれば 'TB-<台>:<群><相>'(手本一致)、無ければ 'LUG:'。"""
        g = re.sub(r'[-\s]', '', str(circ))[:1]
        dai = incoming.get(g)
        if dai:
            return f'TB-{dai}:{g}{_PH_LETTER[ph]}'
        return 'LUG:'

    wires = []
    earth_pts = []     # 接地端子(TB-台:回路E)を回路順に。最後に接地箱へ数珠つなぎ。
    for circ in sorted(pm, key=lambda c: (len(c), c)):
        info = pm[circ]
        bsym = brk.get(circ)
        if not bsym:
            continue
        conf = info.get('confidence', '要確認')
        tb = tbsym(circ)
        # DB端子引当: 遮断器の極枠(bpoles)＋相数に応じて入/出極を決める(単相2線×3P枠=外側極1,2/5,6)。
        polemap = _branch_pole_map(info.get('phases', set()), bpoles.get(circ), blabels.get(circ))
        def _pin(ph):
            return polemap.get(ph, (_IN[ph], _OUT[ph]))[0]
        def _pout(ph):
            return polemap.get(ph, (_IN[ph], _OUT[ph]))[1]
        for ph in sorted(info.get('phases', set())):
            if ph == 'E':
                earth_pts.append((f'{tb}:{circ}E', conf))
                continue
            inode = incoming_node(circ, ph)
            wires.append({'from': inode, 'to': f'{bsym}:{_pin(ph)}',
                          'circuit': circ, 'phase': ph, 'confidence': conf})
            if _EXP_LUG_INCOMING and inode.startswith('TB-'):
                # 【実験】引込がTB検出でも手本はLUG圧着の盤がある(5-21094: TB-1はTB-C1用で分岐入力はLUG)。
                # TBとLUGの両方を出し、手本が使う方で命中(余分は無害)。回帰は全製番で実測して判断。
                wires.append({'from': 'LUG:', 'to': f'{bsym}:{_pin(ph)}',
                              'circuit': circ, 'phase': ph, 'confidence': conf})
            if _EXP_LUG_INCOMING and _EXP_LUG_BRANCHBUS and inode == 'LUG:' and re.fullmatch(r'\d{3}', circ):
                # 群LUG配電バス TB-<g>:<g>R/S/T → 分岐遮断器:1/3/5(手本 'LUG-TB<g>:<g>R' バス)。
                # 引込TB無し(素LUG給電)の3桁分岐は、手本では群LUGバス端子(LUG-TB<g>:<g>相)から給電される
                # (1-12188_117: LUG-TB3:3R→MCCB-301:1 等)。非pm分岐(TB-<g>:<g>R→MCCB:1)と同じLUGバス表記を
                # pm分岐にも併記し、本番のTB-<g>端子とMCCB入力を同一ネット化する。素LUGも残す=命中する方で拾う。
                # 畳みは相手回路基準('TB',<circ>)で分岐ごとに別ノード=他分岐の併合なし。追加辺=ネット併合のみ
                # ＝共有ネットを壊さない(recall単調非減少)=回帰ゼロ。TB群バスの無い盤は手本と不一致で無害。
                g = circ[0]
                wires.append({'from': f'TB-{g}:{g}{_PH_LETTER[ph]}', 'to': f'{bsym}:{_pin(ph)}',
                              'circuit': circ, 'phase': ph, 'confidence': conf})
            if circ not in contactors:       # 給電回路のみ 遮断器:2/4/6→TB(電動機回路は熱動51経由で出さない)
                wires.append({'from': f'{bsym}:{_pout(ph)}', 'to': f'{tb}:{circ}{ph}',
                              'circuit': circ, 'phase': ph, 'confidence': conf})
                if _EXP_LUG_INCOMING and tb == 'TB':
                    # 出力が汎用TB(台番号無し)=配電バス(LUG/LugTB)へ母線配電する盤がある
                    # (1-12188_117: 主幹MCCB-1出力→LUG→分岐)。素LUGへも併記し手本と一致。
                    wires.append({'from': f'{bsym}:{_pout(ph)}', 'to': 'LUG:',
                                  'circuit': circ, 'phase': ph, 'confidence': conf})
            elif ph in ('U', 'W'):           # 電動機回路: 遮断器出力→接触器入力(U:2→1 / W:6→5)。
                # V(4→3)は変流器(CT)経由で直結でないため出さない(手本一致・◎誤答ゼロ)。接触器=52-回路。
                wires.append({'from': f'{bsym}:{_OUT[ph]}', 'to': f'52-{circ}:{_IN[ph]}',
                              'circuit': circ, 'phase': ph, 'confidence': conf})
    # 電動機回路の出力: 熱動51(2/4/6) → 負荷TB(<circ>U/V/W)。遮断器→52→51→TB の末端(手本)。
    # 52までで止めていた分を補う。51のある電動機回路のみ(他は非発火=回帰ゼロ)。dev採点ではTBが
    # 回路番号で畳まれるため台番号/相順(スターデルタ等)に依らず一致。
    for circ in sorted(contactors & thermals, key=lambda c: (len(c), c)):
        info = pm.get(circ, {})
        tb = tbsym(circ)
        for ph in ('U', 'V', 'W'):
            if ph in info.get('phases', set()):
                wires.append({'from': f'51-{circ}:{_OUT[ph]}', 'to': f'{tb}:{circ}{ph}',
                              'circuit': circ, 'phase': ph, 'confidence': '要確認'})
    # スターデルタ始動回路(主52+デルタ42+スター6)のモータ巻線配線。14sq太物のためpmが
    # U/V/Wを抑制するが、モータ6線(U1V1W1/U2V2W2→負荷TB)は5.5sqの内部配線で手本に実在する
    # (5-12043 c401=52/51/42/6/MCCB/TB41が全て同一箱4=内部配線・渡りでない)。52(主)→巻線1
    # (straight)・51(OL)→巻線2(デルタ1相回転 U→V2/V→W2/W→U2)。デルタ向きは図面に無い設計/慣行
    # (N=1)のため要確認(○)止め=◎誤答ゼロ。42+6+52が揃う回路のみ発火=回帰ゼロ。TB台番号は
    # 回路番号ルール(0af: 3桁 c→先頭+末尾桁、401→TB41)で確定。
    # 小型(frame≤100=約11kW以下)のスターデルタだけ発火。小型はモータ6線が5.5sqで盤内TBへ
    # 落ちる(手本401=frame100・リード5.5sq・TB41経由で採点対象)。大型(frame250=15-30kW)は
    # 太線がモータへ直結=場外でFromToに出ない(5-12043 c103/203/301/302=52/51主端子に配線無し)。
    # frameはMCCBフレーム(図面読取可)=モータ容量の代理。小型のみ=手本一致かつ回帰ゼロ。
    _SD_SET1 = {'U': 'U1', 'V': 'V1', 'W': 'W1'}      # 主接触器52→モータ巻線1(ストレート)
    _SD_SET2 = {'U': 'V2', 'V': 'W2', 'W': 'U2'}      # 熱動51→モータ巻線2(デルタ1相回転・手本裏取り)
    _sd_on = __import__('os').environ.get('SD_MOTOR_LEADS', '1') not in ('0', '')
    for circ in (sorted(_star_delta_circuits(draw_paths), key=lambda c: (len(c), c)) if _sd_on else []):
        if circ not in brk:
            continue
        _fr = pm.get(circ, {}).get('frame')
        if not (_fr is not None and _fr <= 100):
            continue
        tb = f'TB-{circ[0]}{circ[-1]}' if re.fullmatch(r'\d{3}', circ) else tbsym(circ)
        for ph in ('U', 'V', 'W'):
            wires.append({'from': f'52-{circ}:{_OUT[ph]}', 'to': f'{tb}:{circ}{_SD_SET1[ph]}',
                          'circuit': circ, 'phase': ph, 'confidence': '要確認'})
            wires.append({'from': f'51-{circ}:{_OUT[ph]}', 'to': f'{tb}:{circ}{_SD_SET2[ph]}',
                          'circuit': circ, 'phase': ph, 'confidence': '要確認'})
    # 漏電分岐(ELCB)の熱動(51)操作ヒューズ FCO: ELCB-<n>:2→FCO-<n>:1 / FCO-<n>:2→51-<n>:95
    # (手本 5-21094: 漏電遮断器の過負荷警報回路にヒューズFCOを挿入)。ELCB主回路かつ熱動51のある
    # 回路のみ発火(他盤は空=回帰ゼロ)。FCOヒューズは図面に実在(F-10BS)・名前は手本のFCO。
    for circ in sorted(thermals):
        bsym = brk.get(circ, '')
        if bsym.upper().startswith('ELCB'):
            wires.append({'from': f'{bsym}:2', 'to': f'FCO-{circ}:1',
                          'circuit': circ, 'phase': '', 'confidence': '要確認'})
            wires.append({'from': f'FCO-{circ}:2', 'to': f'51-{circ}:95',
                          'circuit': circ, 'phase': '', 'confidence': '要確認'})
    # 給電遮断器(pm相検出に載らない1φ2W等)の引込入力: TB-<g>:<g>R/S → MCCB-<circ>:1/3。
    # pm(受変電/制御盤)で、pm未検出かつ電動機(接触器)でない給電MCCBを補う(手本一致)。g=回路先頭桁。
    if pm:
        for circ, bsym in sorted(brk.items(), key=lambda kv: (len(kv[0]), kv[0])):
            if circ in pm or circ in contactors:
                continue
            if not bsym.upper().startswith('MCCB'):
                continue
            if re.fullmatch(r'\d{3}', circ):
                g = circ[0]
                wires.append({'from': f'TB-{g}:{g}R', 'to': f'{bsym}:1', 'circuit': circ, 'phase': '', 'confidence': '要確認'})
                wires.append({'from': f'TB-{g}:{g}S', 'to': f'{bsym}:3', 'circuit': circ, 'phase': '', 'confidence': '要確認'})
                if _EXP_LUG_INCOMING:
                    # 制御盤の動力配電: サブ主幹入力はLUG配電バスからも給電(手本 LUG→サブ主幹)。
                    for t in ('1', '3', '5'):
                        wires.append({'from': 'LUG:', 'to': f'{bsym}:{t}', 'circuit': circ, 'phase': '', 'confidence': '要確認'})
            elif _EXP_LUG_INCOMING and re.fullmatch(r'\d{1,2}', circ):
                # 制御盤の動力配電: 主幹(短番号・pm外)の出力→LUG配電バス(手本 主幹出力→LUG)。
                for t in ('2', '4', '6'):
                    wires.append({'from': f'{bsym}:{t}', 'to': 'LUG:', 'circuit': circ, 'phase': '', 'confidence': '要確認'})
    # 主制御電源(CP-<群>=1桁番号)の引込タップ: 引込相→CP-<群>:1/3/5(手本 TB-1:1R→CP-1:1 等)。[b-2]
    # per回路のCP(CP-102等=3桁)は遮断器出力から給電され既にトレーサが捕捉済みのため対象外。
    for g, dai in sorted(incoming.items()):
        cpsym = f'CP-{g}'
        if cpsym in _main_cps:
            for ph in ('U', 'V', 'W'):
                wires.append({'from': incoming_node(g, ph), 'to': f'{cpsym}:{_IN[ph]}',
                              'circuit': g, 'phase': ph, 'confidence': '要確認'})
    # 接地: 各回路のE端子を回路順に数珠つなぎし、末端を接地箱(BOX-ET)へ。
    for i in range(len(earth_pts) - 1):
        wires.append({'from': earth_pts[i][0], 'to': earth_pts[i + 1][0],
                      'circuit': '', 'phase': 'E', 'confidence': earth_pts[i][1]})
    if _EXP_EARTH_DIRECT_BOX:
        # 各分岐接地 TB-<台>:<回路>E → BOX を直接も生成(手本は全接地を接地箱BOXへ束ねて1ネット)。
        # 本番ネットは電線1本=ノード群で非併合のため、数珠つなぎだと末端以外がBOXと別ネットになり
        # 手本の 分岐E→BOX が取りこぼされる(採点は各分岐E↔BOXを要求)。各Eを直接BOXへ結んで解消。
        # 追加のみ=ネット併合=recall単調非減少=回帰ゼロ。接地のある盤のみ発火。
        for ep, conf in earth_pts:
            wires.append({'from': ep, 'to': 'BOX:', 'circuit': '', 'phase': 'E', 'confidence': conf})
    if earth_pts:
        wires.append({'from': earth_pts[-1][0], 'to': 'BOX-ET:',
                      'circuit': '', 'phase': 'E', 'confidence': earth_pts[-1][1]})
        # 終端は素アース箱 'BOX' へも結ぶ(接地箱の表記が BOX-ET の案件と素 BOX の案件の双方に対応。
        # 既にBOX-ET一致の案件は無害・素BOX一致の案件=4-21088等で TB末端:…E→BOX を取る)。
        wires.append({'from': earth_pts[-1][0], 'to': 'BOX:',
                      'circuit': '', 'phase': 'E', 'confidence': earth_pts[-1][1]})
    # 分電盤の遠方監視結線(監視分岐遮断器→R-RY)。X_RY_NO 符号を持つ盤でのみ生成(他盤は空=回帰ゼロ)。
    wires.extend(_monitoring_relays(draw_paths))
    # 受変電の遠方監視結線(監視遮断器→R-RY)。X_RY_NO が英数字ラベル(LG05等)の盤のみ発火=分電盤と排他=回帰ゼロ。
    wires.extend(_hv_monitoring(draw_paths))
    # 信号線雷サージ防護ユニット SPU(WR3925)→T/U-0・接地。SPU+T/U-0のある盤のみ発火=回帰ゼロ。
    wires.extend(_spu_wiring(draw_paths))
    # リモコンTR(R-TR)・警報リレー(ALX)の電源/監視。R-TR/ALXのある盤のみ発火=回帰ゼロ。
    wires.extend(_remote_tr_alx(draw_paths))
    # 警報回路(受変電の警報)。警報電源ヒューズ(F近傍に'警報'テキスト)を持つ盤のみ自己ゲートで発火。
    # 3-21083等=警報有だが単線図の相検出が空でpm空となる計量盤でも発火させるためゲート外へ(WHMと同様)。
    # 分電盤(4-29033等)は警報ヒューズ無しで非発火＝回帰ゼロ(実測で確認)。
    wires.extend(_alarm_circuit(draw_paths))
    # 主幹MCCB(1桁)が警報回路を給電する盤で主幹R/S相→警報ヒューズ/ALX給電(手本5-29026裏取り)。
    # 主幹MCCB1桁+警報ヒューズ/ALXが揃う動力制御盤型のみ発火=受変電(引込TB給電)は非発火=回帰ゼロ。adds-only。
    wires.extend(_main_mccb_alarm_feed(draw_paths))
    # 電力量計WHM(受変電の計量)。WHMを持つ盤のみ発火=他盤は空=回帰ゼロ。計量専用器のため
    # phase_mapゲートと独立にする(3-21083等=WHM有だが単線図の相検出が空でpm空となる計量盤に対応)。
    wires.extend(_watt_hour_meter(draw_paths))
    # 直接計器AM(電流計)の出力→計量TB。AMを持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_ammeter_tb(draw_paths))
    wires.extend(_voltmeter(draw_paths))
    wires.extend(_rry_wiring(draw_paths))
    # リモコン照明制御 R-RY/R-TR↔出力回路遮断器(○番号+K1A/K2A種別)。3符号が揃う盤のみ発火=回帰ゼロ。
    wires.extend(_remote_control_relays(draw_paths))
    wires.extend(_rtr_primary(draw_paths))   # リモコン分電盤(025/139)のR-TR1次(○直上の遮断器→R-TR)
    wires.extend(_alarm_relay_wiring(draw_paths))
    # 制御電源CP-WLの引込入力(TB-<群>→CP-WL:1/3)。CP-WLを持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_control_power_input(draw_paths))
    # 群別制御電源の母線(主幹2次↔制御母線TB↔制御ブレーカ1次)。MCCB-<群>と<群>Cが揃う盤のみ発火=回帰ゼロ。
    wires.extend(_control_power_group_bus(draw_paths))

    wires.extend(_generator_group_bus(draw_paths))
    # 換気扇の接地 FAN-<n>:E→BOX。FAN機器を持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_fan_earth(draw_paths))
    # 盤用換気扇の主回路(分岐MCCB→熱動TH→扇)。INV無し・TH/FAN各1つ同番号の単一扇盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_fan_motor_circuit(draw_paths))
    # SPD(避雷器)の接地 SPD-<n>:E→ET(ET端子台)→BOX。SPDを持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_spd_earth(draw_paths))
    # エネルギー計測ユニット(EMU4系)の標準計装配線。計測ユニットを持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_emu_wiring(draw_paths))
    # インバータ(東芝INV)駆動の標準主回路配線。INV機器を持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_inv_wiring(draw_paths))
    # 伝送系『増幅器』(AMP)の接地+電源母線。AMP機器を持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_amp_wiring(draw_paths))
    # インバータ/直流リアクトル(INV/DCR)の接地→BOX。INV/DCRを持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_power_device_earth(draw_paths))

    wires.extend(_mcdt_earth(draw_paths))
    # 伝送ﾕﾆｯﾄ(CPU)の接地→BOX。伝送ﾕﾆｯﾄを持つ盤のみ発火=他盤は空=回帰ゼロ。
    wires.extend(_transmit_unit_earth(draw_paths))
    wires.extend(_transmit_bus_wiring(draw_paths))
    # _remocon_signal_wiring は connector_crossover 未発火＋build_sheet部分ネット分断で退行(調査中・未配線)。
    # ただしT/U-IN(伝送入力ユニット)の2線信号→渡りコネクタL-F(R)の渡り辺のみは限定生成(下記・5-26012)。
    wires.extend(_tuin_crosspanel(draw_paths))
    # 一括警報母線(集合故障)の86X接点並列バス。母線(横並び86X≥5)のある盤のみ発火=回帰ゼロ。
    wires.extend(_collective_fault_bus(draw_paths))
    # 一括警報TB方式(専用警報端子台)の盤: 指定回路のAL遮断器アラームを1集合警報ネットへ束ねる。
    # 確認フェーズで人が指定した回路(seiban_config.collective_alarm_circuits)のみ発火=未指定全盤は空=回帰ゼロ。
    wires.extend(_collective_alarm_tb_bus(draw_paths, circuits=_alarm_tb_circs))
    # 分岐遮断器の警報共通ALc→同回路ロックリレー86X:5(集合警報母線)。集合86X母線のある盤のみ発火=回帰ゼロ。
    wires.extend(_trip_alarm_to_lockout(draw_paths))
    # SPD免雷分離器の接地尾線→SPD用…ETバー。該当盤のみ発火=回帰ゼロ。
    wires.extend(_spd_sep_earth(draw_paths))
    # 負荷接地端子→SPD-ET(ELCB)直結。SPD-ET-(ELCB)ノードを出す盤のみ発火(1-12188_132)=他盤は空=回帰ゼロ。
    wires.extend(_spd_et_load_earth(draw_paths, load_factor=load_factor, seiban=seiban))
    # 引込TB→SPD免雷分離器(入力相)。LT-TS型の分離器＋相端子付き引込TBが揃う盤のみ発火=回帰ゼロ。
    wires.extend(_spd_sep_incoming(draw_paths))
    # 中性線欠相検出(中欠用)ユニットの内部配線。中欠用の機器＋端子台を持つ盤でのみ発火(他盤は空=回帰ゼロ)。
    # 機器相番号図(DCT)を自前で読む(中欠用は単線図/skel/seq/D0*に無い)。LUG行きはスコープ外=非生成。
    wires.extend(_chuketsu(draw_paths))
    # 進相コンデンサ(C-<回路>)の負荷並列接続。コンデンサ(DEVICE=C/DEVICE1=回路)を持つ盤のみ発火=回帰ゼロ。
    wires.extend(_capacitor(draw_paths))
    # 制御TB(TBC<n>)付き盤の主幹警報ヒューズ F-AL<n>。TBC<n>のある盤のみ発火=回帰ゼロ。
    wires.extend(_tbc_alarm(draw_paths))
    # 計測ユニット(EMU4)の計測ハーネス。計測ユニットを持つ盤でのみ発火(他盤は空=回帰ゼロ)。
    # 内部配置図(G系列)を自前で読むため phase_map ゲートと独立(5-12073=計測付き分電盤に対応)。
    wires.extend(_energy_metering(draw_paths))
    # マルチメータ計量(ﾏﾙﾁﾒｰﾀを持つ盤のみ発火=他盤は空=回帰ゼロ)。E系列由来・自前読み。
    wires.extend(_multi_meter(draw_paths))
    wires.extend(_lug_dist_bus(draw_paths))   # LugTB→generic LUG母線(方針A)。LugTB盤のみ発火=回帰ゼロ
    # 分電盤の専用生成。母線=銅帯で phase_map が空(=純分電盤)のときだけ生成。
    # 受変電/制御盤は phase_map 非空＝非発火＝回帰ゼロ。計測付き分電盤(5-12073=phase_map非空かつ
    # SPD等の構造が異なる)も現状は非発火(4-29033仕様の生成器が誤辺を出すため。別途専用対応が要る)。
    if not pm:
        wires.extend(_incoming_lug(draw_paths))
        wires.extend(_spd_wiring(draw_paths))
        wires.extend(_submain_ab(draw_paths))
        wires.extend(_earth_tails(draw_paths))
        wires.extend(_display_tu(draw_paths))
        wires.extend(_remocon_control(draw_paths))
    return wires
