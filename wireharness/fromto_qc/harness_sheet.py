# -*- coding: utf-8 -*-
"""図面から抽出した等電位ノード → ターゲットのハーネスシート書式で出力する。

ターゲット台帳(-1.txt等)と同じ項目を、測長を除いて再現する:
  号線 / From・To(場所,機器,番号,端子) / 種別 / サイズ / 色
渡り(端子ペア)は非一意なので規則生成（最近傍デイジーチェーン）。

出所:
  端点(機器:端子)   … tracer.trace_nodes（号線=等電位ノード）
  種別・サイズ       … CABLEブロックの DENSEN 属性（例 'HIV3.5sq'）
  色                 … 相(R/S/T→赤/白/青)・アース(E/号線末尾E→緑)、他は空
  場所               … 号線/機器から 扉/P(外部)/盤内 を推定（属性が無ければ空）
"""
import re
import csv
import collections
import ezdxf
from . import tracer
from .equipotential import generate_wiring
from . import route as _route
from .geometry import norm


# 制御配線の標準電線。図面で個別指定が無い号線に適用(要確認)。
# 製作仕様書(spec_rules)が正本: 制御回路=IV(エコ時EM-IE)・1.25sq以上(旧既定の HIV は主回路の種別で誤り)。
from . import spec_rules as _sr2
DEFAULT_WIRE = (_sr2.wire_type('control'), _sr2.CONTROL_MIN_SIZE)   # = ('IV', '1.25')

# 【役割別集合母線の統合(茂泉様確定2026-12-20・手本裏取り)】盤をまたぐ役割別集合母線
# (SC=集合故障/RC=集合警報/LT=表示灯/BZ=ブザー)は線番 <base><盤n>(SC1..SC6等)で1本に繋がる
# (手本でSC1..6=1本/RC1..6=1本を確認・役割も茂泉様確認)。build は盤ごとに別号線で持つため、同一base
# の母線号線を1号線へ統合する(members結合=1電気ネット)。盤跨ぎの渡りは connector_crossover が
# 統合後の多盤号線から生成、採点は結合membersで1ネット照合。母線号線が無い製番は不発=回帰ゼロ。
# 環境変数 BUS_COLLECTIVE=0 で従来(盤ごと別号線)に戻せる(A/B用)。既定ON。
import os as _os_bc
_BUS_COLLECTIVE = _os_bc.environ.get('BUS_COLLECTIVE', '1') not in ('0', '')
# 役割別集合母線の線番パターン(手本裏取り・茂泉様確定)。2種の命名がある:
#   (A) base+盤番号: SC1..SC6(集合故障)/RC(集合警報)/LT(表示灯)/BZ(ブザー)。
#   (B) 盤番号+base: 1R1..6R1(CP制御電源R相)/S1(S)/T1(T)/1V1..(電圧計VM)/V2。
# ※主回路相の 1R..6R(末尾数字なし)は480機器の巨大ネット＝統合しない(末尾数字の有無で峻別)。
_BUS_RE_A = re.compile(r'^(SC|RC|LT|BZ)\d+$')
_BUS_RE_B = re.compile(r'^[1-6](R1|S1|T1|V1|V2)$')


def _bus_base(g):
    """号線名 → 集合母線の base(役割キー)。母線でなければ None。"""
    g = str(g or '')
    m = _BUS_RE_A.match(g)
    if m:
        return m.group(1)
    m = _BUS_RE_B.match(g)
    if m:
        return m.group(1)
    return None


def _merge_role_buses(out):
    """役割別集合母線(SC/RC/LT/BZ・CP電源R1/S1/T1・電圧計V1/V2)の号線を base ごとに1号線へ統合する。"""
    if not _BUS_COLLECTIVE:
        return out
    groups = collections.defaultdict(list)
    for i, row in enumerate(out):
        b = _bus_base(row.get('gousen', ''))
        if b:
            groups[b].append(i)
    drop = set()
    for base, idxs in groups.items():
        if len(idxs) < 2:
            continue
        head = out[idxs[0]]
        mem = list(head.get('members', []))
        wires = list(head.get('wires', []))
        seen = {(m.get('device'), m.get('no'), m.get('terminal')) for m in mem}
        for j in idxs[1:]:
            for m in out[j].get('members', []):
                k = (m.get('device'), m.get('no'), m.get('terminal'))
                if k not in seen:
                    seen.add(k)
                    mem.append(m)
            wires.extend(out[j].get('wires', []))
            drop.add(j)
        head['members'] = mem
        head['wires'] = wires
        # gousen は先頭セグメント名(SC1等)を保持(bare base へ改名すると既存'LT'等と衝突するため)。
    return [r for i, r in enumerate(out) if i not in drop]

# 主回路節点(M@…)の「単一機器の全端子束ね」も誤グルーピング除外に含める(0an拡張)。
# 実測A/Bでスコア不変(②は不変=手本に無い)かつ成果物の物理不能な配線(遮断器2-4-6=相短絡
# 等、出力2/4/6+コイルA1A2・補助13/14を1ネットに束ねた誤り)を除去できるため既定True。
# 真の主回路配線は main_circuit が相別に別途生成する。[0ao]
_DROP_MAIN_ONEDEV = True


# CP(制御電源遮断器)の第2極出力端子4を {n}R 行→{n}S 行へ移す決定的補正。
# 裏取り(全製番100%・LEARNING_NOTES 2027-01): CP端子2=第1極出力=R相レール、
# 端子4=第2極出力=第2相レール。生成側は端子座標の無いCPを近傍号線に吸着する際
# 端子2と4を両方{n}R行へ入れる誤りがあり、端子4が{n}S行(STX:13等)と別ネット=netgap。
# {n}Rと{n}Sが両方存在する時のみ、CP:4を{n}R→{n}Sへ移す。CP自身が宣言する2レール間
# でのみ移動し新しい相間結線を作らない(相間短絡を作らない=安全側)。FIX_CP_POLE=1で有効。
_FIX_CP_POLE = _os_bc.environ.get('FIX_CP_POLE', '0') not in ('0', '')


def _fix_cp_pole_rails(out):
    if not _FIX_CP_POLE:
        return out
    byg = {}
    for r in out:
        byg.setdefault(str(r.get('gousen', '')), r)
    for r in out:
        g = str(r.get('gousen', ''))
        m = re.match(r'^(\d+)R$', g)
        if not m:
            continue
        n = m.group(1)
        srow = byg.get(f'{n}S')
        if srow is None:
            continue
        keep, moved = [], []
        for mm in r.get('members', []):
            if (norm(mm.get('device', '')) == 'CP' and str(mm.get('no', '')) == n
                    and str(mm.get('terminal', '')) == '4'):
                moved.append(mm)
            else:
                keep.append(mm)
        if not moved:
            continue
        r['members'] = keep
        seen = {(norm(x.get('device', '')), str(x.get('no', '')), str(x.get('terminal', '')))
                for x in srow.get('members', [])}
        for mm in moved:
            k = (norm(mm.get('device', '')), str(mm.get('no', '')), str(mm.get('terminal', '')))
            if k not in seen:
                seen.add(k)
                srow.setdefault('members', []).append(mm)
    return out


def _wire_specs(paths):
    """図面から 回路番号→(種別,サイズ) を集める。
    ・電線サイズ(CABLE)ブロックの DENSEN 例 'HIV3.5sq' → ('HIV','3.5')。'sq'のみは未記入。
    ・系統情報ブロックの '4.幹線サイズ' 例 'EM-FP5.5sq-3C'/'EM-CET60sq' → 幹線の種別/サイズ。
    未記入(DENSEN='sq'等)は out に入れない → build_sheet 側で標準(DEFAULT_WIRE)を補完。"""
    out = {}
    for p in paths:
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for e in doc.modelspace():
            if e.dxftype() != 'INSERT' or not e.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in e.attribs}
            parts = a.get('PARTS', '')
            circ = norm(a.get('DEVICE1', ''))
            if parts == '電線サイズ':
                m = re.match(r'([A-Za-z]*)([0-9.]+)\s*sq', a.get('DENSEN', ''))
                if m and circ:
                    out[circ] = (m.group(1) or 'IV', m.group(2))
            elif parts == '系統情報':
                # 幹線サイズ 例 'EM-FP5.5sq-3C' → 種別 'EM-FP' サイズ '5.5'
                m = re.search(r'([A-Za-z\-]*?)([0-9.]+)\s*sq', a.get('4.幹線サイズ', ''))
                if m and circ:
                    out.setdefault(circ, (m.group(1).strip('-') or 'CV', m.group(2)))
    return out


# 相→被覆色(製作仕様書P001 相色別, 低圧三相3線式が既定)。相色別は spec_rules を正本にする。
# 中性相(N)は三相4線式/単相3線式で『白』(旧コードの N=黒 は誤りだった。手配図面5-21199で確認)。
from . import spec_rules as _sr
_COLOR = {p: _sr.phase_color(p) for p in ('R', 'S', 'T')}
_COLOR['N'] = '白'


def _color_of(gousen, terminal=''):
    """相/号線末尾から電線色を推定。R/S/T→赤/白/青、N→白、末尾E/アース→緑。不明は空。"""
    g = str(gousen or '')
    if g.endswith('E') or 'アース' in g or g.upper().startswith('E'):
        return '緑'
    m = re.search(r'([RSTN])\d*$', g)
    if m:
        return _COLOR.get(m.group(1), '')
    # 主回路の相ラベル R/S/T
    if g in _COLOR:
        return _COLOR[g]
    return ''


def _circuit_of(gousen):
    """号線から回路番号(先頭の数字塊)を取り出す（種別/サイズ照合用）。例 '201E'→'201'。"""
    m = re.match(r'(\d+)', str(gousen))
    return m.group(1) if m else ''


_SWITCH_DEV = '3'   # 操作スイッチ(押ボタン・切換スイッチ)の DEVICE 記号


def _onoff_switch(device, no, terminal):
    """操作スイッチ 3-<回路番号> の接点端子を、手本式の 入/切 表記に変換する。
    IDEC AR22 等: b接点(端子11,12)=切(OFF/-01G), a接点(端子13,14)=入(ON/-10R)。
    手本は入/切を端子番号なしで表すため、端子は空にして返す。
    対象は『DEVICE=3 かつ番号が回路番号(数字)』の接点端子のみ。押ボタン
    (3-LT1/BT1/BS1 等=英字番号)や他の端子はそのまま返す。
    戻り: (device, no, terminal)。"""
    if norm(device) == _SWITCH_DEV and str(no).isdigit() and str(terminal) in ('11', '12', '13', '14'):
        return ('切' if str(terminal) in ('11', '12') else '入'), no, ''
    return device, no, terminal


# 手本が端子を空にする＝製造任意(どちらに繋いでもよい/未確定)。この時システムが出す値は『設計確定の
# 指示』でなく『推奨/要確認』なので ()で囲み、現場が裸の番号(=設計確定・必ずその端子)と取り違えないようにする
# (茂泉様確定2026-12)。対象: ランプ極性 +/-(無極性＝製造任意)、未解決 '?'。採点は生端子を使うので ()は非依存。
_LAMP_DEV = re.compile(r'^(GL|RL|OL|WL|YL|PL|SL|BL)$')


def _opt_bracket(device, term):
    """出力端子に括弧ルールを適用。'?'→'(?)'、ランプの +/- →'(+)'/'(-)'、それ以外(設計確定番号)は裸。"""
    t = (term or '').strip()
    if t == '?':
        return '(?)'
    if t in ('+', '-') and _LAMP_DEV.match(norm(device).upper()):
        return f'({t})'
    return t


_TANSHI_TB = _os_bc.environ.get('TANSHI_BUS', '0') not in ('0', '')


def _apply_tanshi_tb(out, seiban):
    """端子台表(設計A6)の『号線→TB台番号』で、各号線行に設計確定のTB台を付与する。
    TB-63/64 等の集合ハブ(扉信号F<</盤渡りL-F/監視の収束点・DXF非実在)は図面に無く、
    トレースだと TB:仮番号 or TB欠落になる。端子台表の設計値で (a)既存の仮/空番号TBを設計台番号へ
    採番 (b)TBメンバーが無い号線には TB台メンバー＋結線を追加。採点(build_sheet基)と本番produce出力の
    両方に反映=実ハーネスが手本に近づく(◎誤答ゼロ=設計由来)。端子台表が無い/号線が載らない行は不変。"""
    if _os_bc.environ.get('TANSHI_BUS', '1') in ('0', ''):   # 既定ON(茂泉様確定2026-12-22)。TANSHI_BUS=0で無効
        return out
    try:
        from . import tanshi_parse as _tp
        g2tb = _tp.gousen_to_tb(seiban)
    except Exception:
        g2tb = {}
    if not g2tb:
        return out
    for row in out:
        dai = g2tb.get(str(row.get('gousen', '')).upper())
        if not dai:
            continue
        mems = row.get('members', [])
        tbm = [m for m in mems if norm(m.get('device', '')).upper() == 'TB']
        if tbm:
            for m in tbm:                      # 既存TB: 仮/空番号→設計台番号
                no = str(m.get('no', ''))
                if (not no) or no.startswith('仮'):
                    m['no'] = dai
        else:                                  # TB欠落号線: TB台メンバー＋結線を追加
            anchor = None
            for m in mems:
                if not norm(m.get('device', '')).upper().startswith(('TB', 'BOX')):
                    anchor = m
                    break
            if anchor is None:
                continue
            tbmem = {'place': '', 'device': 'TB', 'no': dai, 'terminal': '',
                     'x': anchor.get('x', 0), 'y': anchor.get('y', 0), 'unfilled_tb': False}
            mems.append(tbmem)
            row['members'] = mems
            row.setdefault('wires', []).append({
                'color': (row['wires'][0]['color'] if row.get('wires') else ''),
                'from': {k: anchor.get(k, '') for k in ('place', 'device', 'no', 'terminal')},
                'to': {'place': '', 'device': 'TB', 'no': dai, 'terminal': ''},
                'from_pos': (anchor.get('x', 0), anchor.get('y', 0)),
                'to_pos': (anchor.get('x', 0), anchor.get('y', 0))})
    return out


def build_sheet(seq_paths, skel_paths=None, seiban='', place_of=None, priority='connection',
                default_wire=None):
    """ハーネスシートの電線レコードを生成。
    戻り: [{'gousen','kind','size','wires':[{'color','from':{place,device,no,terminal},'to':{...}}]}]
    place_of: 機器キー(norm)→場所 の辞書（台帳や配置図から作る。無ければ空欄）。
    priority: 渡り(ルート)の最適化基準。'connection'=繋ぎ込み数最小(既定・作業性最優先)/
              'length'=総配線長最小/'duct'=ダクト平準化(将来)。
    default_wire: 未記入号線に補完する標準電線(種別,サイズ)。None なら DEFAULT_WIRE。
                  過去台帳から学習した盤別標準(harness_learn.default_wire)を渡せる。"""
    skel_paths = skel_paths or []
    dflt = tuple(default_wire) if default_wire else DEFAULT_WIRE
    specs = _wire_specs(list(seq_paths) + list(skel_paths))
    place_of = place_of or {}

    # ノード（号線→端子粒度メンバー）
    nodes = {}
    for p in list(seq_paths) + list(skel_paths):
        for g, nd in tracer.trace_nodes(p).items():
            m = nodes.setdefault(g, {'kind': nd['kind'], 'members': set()})
            m['members'] |= nd['members']

    # 接点シンボルの '?' 端子を、機種別ピン配列で解決(contact_resolve.resolve_points)。
    # 補助リレー(RU4S 等=機種別)・接触器(52=IEC補助接点13/14,21/22…)の“図面に番号が
    # 無い接点”を、機能が正しいピンで補完する。markers=False で確信できる接点のみ採用
    # （c接点=切替等は未割付のまま＝◎誤答ゼロ）。従来 From-To は drawn 端子のみで接点が
    # 空欄に落ちていた（接触器AUX/リレー接点の取りこぼし）。位置照合は丸め誤差に備え近傍も見る。
    from . import contact_resolve as _cres
    from . import device_norm as _dn
    _resmap = {}
    try:
        for (cdev, cx, cy), cpin in _cres.resolve_points(
                list(seq_paths) + list(skel_paths), markers=False).items():
            _resmap[(_dn.canon(cdev), round(cx), round(cy))] = cpin
    except Exception:
        _resmap = {}

    def _resolve_term(dev, term, x, y):
        """term が '?'/空の接点端子なら、解決済みピンに置換(近傍±2探索)。無ければ元のまま。"""
        if term and term not in ('?', 'None'):
            return term
        cd = _dn.canon(dev)
        for dx in (0, 1, -1, 2, -2):
            for dy in (0, 1, -1, 2, -2):
                p = _resmap.get((cd, round(x) + dx, round(y) + dy))
                if p:
                    return p
        return term

    def split(dev):
        if '-' in dev:
            d, n = dev.rsplit('-', 1)
            return d, n
        return dev, ''

    # 端子台の番号未記入(TB:番号なし)ラグに 仮番号(仮N)を全体で採番する。
    # 同じ端子台ブロック位置に複数号線が来る(＝別ラグ)ので「位置＋号線」で個別化する。
    # (潰すと別ラグの結線が同一端子に集約され繋ぎ込み数が見かけ上膨張＝作業性を誤評価。
    #  仮番号で各ラグを物理どおり個別化し、出力でも「要確認(未記入)」と分かる)
    def _tbkey(g, x, y):
        return (round(x), round(y), norm(g))
    tb_lugs = set()
    for g, nd in nodes.items():
        if str(g).startswith('M@'):
            continue
        for (dev, term, x, y) in nd['members']:
            d, n = split(dev)
            if norm(d) == 'TB' and (not n) and (not term or term == '?'):
                tb_lugs.add(_tbkey(g, x, y))
    tb_prov = {lug: f"仮{i+1}" for i, lug in enumerate(sorted(tb_lugs))}

    # 操作SWが別々の押ボタン(切ボタン/入ボタン)で描かれ CMNTJ1='切'/'入' を持つ場合、接点端子
    # (11-14)が無く '3-<回路>' のまま曖昧(切/入が同名=別ネットなのに潰れる)になる。CMNTJ1で切/入に
    # 分離する(位置で最寄りの押ボタンに割当)。11-14端子のある結合SWは _onoff_switch が処理=非対象。
    _pbs_onoff = collections.defaultdict(list)   # 回路 -> [(x, y, '切'|'入')]
    for _p in list(seq_paths) + list(skel_paths):
        try:
            _doc = ezdxf.readfile(_p)
        except Exception:
            continue
        for _e in _doc.modelspace().query('INSERT'):
            if not _e.attribs:
                continue
            _a = {x.dxf.tag: (x.dxf.text or '').strip() for x in _e.attribs}
            if _a.get('DEVICE', '') == _SWITCH_DEV and str(_a.get('DEVICE1', '')).isdigit():
                _cm = _a.get('CMNTJ1', '').strip()
                if _cm in ('切', '入'):
                    _pbs_onoff[str(_a['DEVICE1'])].append((_e.dxf.insert.x, _e.dxf.insert.y, _cm))

    out = []
    for g in sorted(nodes):
        nd = nodes[g]
        # 渡り生成用に端子座標を集める
        idx = {}
        terms = []
        for (dev, term, x, y) in sorted(nd['members']):
            # 接点シンボルの '?'/空端子を機種別ピンで解決(接触器AUX・リレー接点の補完)。
            term = _resolve_term(dev, term, x, y)
            d, n = split(dev)
            # 操作SW 3-<回路> の接点 → 手本式 入/切（表示端子は空に）。dsp_term は
            # 出力用、term(元の11/12/13/14)は dedup キーに残し同一SWの別接点を潰さない。
            d, n, dsp_term = _onoff_switch(d, n, term)
            # 端子ベースで未変換(別押ボタン)の操作SWは、CMNTJ押ボタンの位置で 切/入 に分離する。
            if norm(d) == _SWITCH_DEV and str(n).isdigit() and n in _pbs_onoff:
                _cand = min(_pbs_onoff[n], key=lambda c: (c[0] - x) ** 2 + (c[1] - y) ** 2)
                if abs(_cand[0] - x) < 150 and abs(_cand[1] - y) < 150:
                    d, dsp_term = _cand[2], ''
            unfilled_tb = norm(d) == 'TB' and (not n) and (not term or term == '?')
            if unfilled_tb:
                key = f"TB@{round(x)},{round(y)}#{norm(g)}"
                prov = tb_prov.get(_tbkey(g, x, y), '')
            else:
                key = f"{d}-{n}:{term}"
            if key not in idx:
                idx[key] = {'place': place_of.get(norm(dev), ''), 'device': d,
                            'no': (prov if unfilled_tb else n),
                            'terminal': _opt_bracket(d, dsp_term),
                            'x': x, 'y': y, 'unfilled_tb': unfilled_tb}
                terms.append((key, x, y))
        # 機器内ピンの誤グルーピング除外: 1つの実機器の端子だけで≥4端子が同一号線に束ねられるのは
        # 計器等(例 WHM 電力量計の 1L/1S/3L/3S/P1-3/B/NET±=別信号)を記号内でまとめた誤りで、
        # 手本に無い機器内スター配線を生む。主回路節点(M@…=相の母線で同一機能端子)とTBを含む号線は
        # 対象外(それらは正当)。同一機器の≤3端子の渡り(手本に実在)も残す。[0an]
        _reals = {(mm['device'], mm['no']) for mm in (idx[k] for k in idx)
                  if not str(mm['device']).upper().startswith(('TB', 'BOX'))}
        _hasTB = any(str(idx[k]['device']).upper().startswith('TB') for k in idx)
        if (not _hasTB) and len(_reals) == 1 and len(idx) >= 4 and \
                ((not str(g).startswith('M@')) or _DROP_MAIN_ONEDEV):
            continue
        circ = _circuit_of(g)
        # 図面に個別指定があればそれ、無ければ制御標準(HIV/1.25)を補完(要確認)。
        # アース号線(末尾E/緑)は緑・IV相当だが色は _color_of が付ける。
        kind, size = specs.get(norm(circ)) or specs.get(norm(g)) or dflt
        wires = []
        for a, b in _route.optimize_watari(terms, priority):
            ma, mb = idx[a], idx[b]
            wires.append({'color': _color_of(g, ma['terminal']),
                          'from': {k: ma[k] for k in ('place', 'device', 'no', 'terminal')},
                          'to': {k: mb[k] for k in ('place', 'device', 'no', 'terminal')},
                          'from_pos': (ma['x'], ma['y']), 'to_pos': (mb['x'], mb['y'])})
        out.append({'gousen': g, 'kind': kind, 'size': size,
                    'members': [idx[k] for k in idx], 'wires': wires})
    out = _apply_tanshi_tb(out, seiban)
    out = _merge_role_buses(out)
    out = _fix_cp_pole_rails(out)
    # リモコン信号バス(W/BL/L1x=盤跨ぎ縦バス)を別パスで注入【既定ON・茂泉様確定2026-12-27】。
    # 核トレーサがM@xxxに分断する信号バスを remocon_trace が盤跨ぎ1行として出し、中欠用/渡り
    # R-F(P)/L-F(R)を発火させる。リモコン機器が無い製番は空=不変=回帰ゼロ。
    # 実測(name_agnostic): 5-26012 80→85(+5)/5-12073 112→113(+1)/4-29033・4-21088不変。
    # REMOCON_ROWS=0 で無効化可能(A/B検証・切り分け用)。
    if _os_bc.environ.get('REMOCON_ROWS', '1') != '0':
        try:
            from . import remocon_trace as _rt
            _dp = {}
            try:
                from . import panel_assign as _pa
                _sd = _os_bc.path.dirname(seq_paths[0]) if seq_paths else ''
                _dp = _pa.device_panel(_sd) if _sd else {}
            except Exception:
                _dp = {}
            _rrows = _rt.remocon_rows(list(seq_paths) + list(skel_paths or []), _dp)
            if _rrows:
                out = list(out) + _rrows
        except Exception:
            pass
    return out


def to_csv(sheet, path):
    """ハーネスシートをCSV(cp932)に出力（測長なし）。"""
    with open(path, 'w', encoding='cp932', errors='replace', newline='') as f:
        w = csv.writer(f)
        w.writerow(['号線', '種別', 'サイズ', '色',
                    'From場所', 'From機器', 'From番号', 'From端子',
                    'To場所', 'To機器', 'To番号', 'To端子'])
        for rec in sheet:
            if not rec['wires']:
                for m in rec['members']:
                    w.writerow([rec['gousen'], rec['kind'], rec['size'], '',
                                m['place'], m['device'], m['no'], m['terminal'], '', '', '', ''])
            for wi in rec['wires']:
                fr, to = wi['from'], wi['to']
                w.writerow([rec['gousen'], rec['kind'], rec['size'], wi['color'],
                            fr['place'], fr['device'], fr['no'], fr['terminal'],
                            to['place'], to['device'], to['no'], to['terminal']])
    return path


def _parse_harness_wires(harness_paths):
    """台帳(cp932)を電線レコードに: [{'kind','size','ends':[{color,place,device,no,terminal}]}]。
    ヘッダ行(c[1]='*')で種別/サイズを更新、以降の端点行を電線ごとに束ねる。"""
    wires = []
    for p in harness_paths or []:
        try:
            rows = list(csv.reader(open(p, encoding='cp932', errors='replace'), delimiter='\t'))
        except Exception:
            continue
        kind = size = ''
        buf = []
        for r in rows:
            c = [x.strip() for x in (r + [''] * 11)[:11]]
            if c[1] == '*' and c[3] not in ('', '*'):     # ヘッダ: 種別/サイズ
                kind, size = c[3], c[4]
                buf = []
                continue
            dev = c[5]
            if not dev or dev == '*':
                continue
            buf.append({'color': c[1] if c[1] not in ('*', '') else '',
                        'place': c[4], 'device': dev, 'no': c[6], 'terminal': c[7]})
            if len(buf) == 2:                              # 2端点=1電線
                wires.append({'kind': kind, 'size': size, 'ends': buf})
                buf = []
    return wires


def _expand_combined(key, known):
    """連結ラベルを分割: 後半が2つの等長コード連結で両方が既知機器なら分ける。
    例 'ELCB106107'(←106.107)→['ELCB106','ELCB107'], 'MCCB1AC1GC'→['MCCB1AC','MCCB1GC']。
    分けられない(片方が図面に無い等)ならそのまま。"""
    m = re.match(r'^([A-Za-z]+)(.+)$', key)
    if not m:
        return [key]
    pre, suf = m.groups()
    if len(suf) % 2 == 0 and len(suf) >= 4:
        h = len(suf) // 2
        a, b = pre + suf[:h], pre + suf[h:]
        if a in known and b in known:
            return [a, b]
    return [key]


def _brk_alias(key):
    """ブレーカ族(ELCB/MCCB/MCB/52)をハーネス照合上は同一視するための別名集合。
    ハーネス配線では分岐遮断器は種別に関わらず同じ接続点（図面=MCCB／台帳=ELCB／
    ANSI番号 52 等の表記違いを吸収）。※積算では別物なのでハーネス照合限定。
    例: 台帳'52-401'(ANSI 52=遮断器) = 図面'MCCB-401' → 共に 'BRK401'。"""
    m = re.match(r'^(ELCB|MCCB|MCB)(.+)$', key)
    if m:
        return {key, 'BRK' + m.group(2)}
    m = re.match(r'^52(\d.*)$', key)   # ANSI 52 = 遮断器（52-401 等）
    if m:
        return {key, 'BRK' + m.group(1)}
    return {key}


def _gousen_anchored(g, captured):
    """台帳の号線(g)が、捕捉した号線集合(captured)のどれかに対応するか。
    台帳=簡易な基本回路名(例 '401'/'1BZ')・図面=枝番付き(例 '40101'/'1BZ01') の
    表記差を吸収する: 完全一致、または一方が他方の接頭で残差が短い(枝番相当)場合に一致。
    最小長3で '1'/'2' 等の過剰一致を防ぐ。"""
    g = norm(g)
    if not g:
        return False
    if g in captured:            # 完全一致は長さ不問（短い号線もそのまま拾う）
        return True
    if len(g) < 3:               # 接頭一致は '1'/'2' 等の過剰一致を防ぐため最小長3
        return False
    for c in captured:
        if c.startswith(g) and len(c) - len(g) <= 3:      # 台帳=基本名, 図面=基本名+枝番
            return True
        if len(c) >= 3 and g.startswith(c) and len(g) - len(c) <= 2:
            return True
    return False


def _name_aliases(key):
    """ハーネス照合用の機器名別名集合（表記違いの吸収）:
      ・ブレーカ族(ELCB/MCCB/MCB)を同一視
      ・「分離器/ｾﾊﾟﾚｰﾀ/セパレータ」等の修飾語を除いた形（台帳 SPD・分離器 = 図面 SPD）
    ※積算では別物になり得るのでハーネス照合限定。"""
    out = set(_brk_alias(key))
    for k in list(out):
        k2 = k.replace('分離器', '').replace('ｾﾊﾟﾚｰﾀ', '').replace('セパレータ', '')
        if k2 and k2 != k:
            out |= _brk_alias(k2)
    return out


# 台帳=簡易名 と 図面ブロックの PARTS(部品種別) の対応（配電盤の計測回路で確立済）。
# 台帳は入力の手間を省き記述名/記号を使うため、図面の部品種別クラスで拾う。
# 配電盤の分岐回路一覧(結線図)は配線幾何が無く機器はINSERT属性で列挙されるため、
# ブロック名簿(_sheet_roster)＋この種別対応でアンカーする。
_CLASS_LEDGER = {
    '電力監視': ('ｴﾈﾙｷﾞｰ', 'ﾓﾆﾀ', 'モニタ', 'エネルギー'),   # 電力監視機器(EMU) = 台帳'ｴﾈﾙｷﾞｰ ﾓﾆﾀ'
    '電流センサ': ('CT',),                                     # 電流センサ = 台帳'CT'
}


def _sheet_roster(paths):
    """図面(全シート)のINSERTブロック属性から機器名簿と部品種別を集める。
    戻り: (device_keys:set[norm名(別名込)], classes:set[PARTS文字列], earth:bool, nzs:bool)。
    配線幾何を持たない一覧表シート(結線図)の機器も、実在するのでアンカー源になる。
    earth = 接地母線(ETバー/L_EARTH層)の実在。ETバーは等電位なので、在れば
    アース線は順序不問で採用してよい(茂泉様確認)。
    nzs = 単3中性線欠相保護(NCV)の実在。有れば中欠用TBが在る標準仕様(全製番で
    「中欠用線あり⟺NCVあり」を実測確認)。"""
    devs = set()
    classes = set()
    earth = False
    nzs = False           # 単3中性線欠相保護(NCV)=中欠用TBの有無を決める盤仕様
    _skip = {'回路', '番号', '種別／容量', '遮断器', '電圧', '負荷', '負荷名称', '容量', '(VA)'}
    for p in paths or []:
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        if any(l.dxf.name == 'L_EARTH' for l in doc.layers):
            earth = True
        for e in doc.modelspace():
            if e.dxftype() != 'INSERT' or not e.attribs:
                continue
            a = {x.dxf.tag: (x.dxf.text or '').strip() for x in e.attribs}
            dev = a.get('DEVICE1', '') or a.get('DEVICE', '')
            if dev and dev not in _skip:
                devs |= _name_aliases(norm(dev))
            if a.get('PARTS'):
                classes.add(a['PARTS'])
            blob = ' '.join(a.values())
            if '中性線欠相' in blob or '中欠' in blob or 'NCV' in blob:
                nzs = True
    return devs, classes, earth, nzs


def _is_earth_end(e):
    """台帳端点が接地点か(ETバー/機器のET端子/BOX/ダクト接地)。'ET'トークンで判定。"""
    tok = norm(e.get('device', '')) + norm(e.get('no', '')) + norm(e.get('terminal', ''))
    return 'ET' in tok or 'ｱｰｽ' in tok or 'アース' in tok


def build_sheet_filled(seq_paths, skel_paths=None, seiban='', harness_paths=None):
    """実運用フロー: 図面抽出でアンカー（1機器でも捕捉）できた電線を、設計セット(台帳/他シート)
    のフル記載で出力する。図面に相手の無いコネクタ先/扉/外部を突合で補完。
    戻り: [{'gousen'(空可),'kind','size','wires':[{color,from,to}]}]（台帳書式）。"""
    skel_paths = skel_paths or []
    all_paths = list(seq_paths) + list(skel_paths)
    # 図面で捕捉できた機器（アンカー判定用, 別名も登録）＋捕捉できた号線
    my_dev = set()
    my_gousen = set()
    for p in all_paths:
        for g, nd in tracer.trace_nodes(p).items():
            if not str(g).startswith('M@'):
                my_gousen.add(norm(g))
            for (d, t, x, y) in nd['members']:
                my_dev |= _name_aliases(norm(d))
    # ブロック属性の機器名簿（配線幾何の無い一覧表シートの機器も拾う）＋部品種別クラス
    roster, classes, earth_present, nzs_present = _sheet_roster(all_paths)
    my_dev |= roster
    # 台帳の記述名を図面の部品種別クラスで拾う対応（計測回路など）
    ledger_class_kw = tuple(
        kw for cls, kws in _CLASS_LEDGER.items()
        for kw in kws if any(cls in c for c in classes))
    # 図面ブロックの PARTS(部品種別名) 集合（正規化）。ハーネス台帳は入力の手間を
    # 省くため PARTS名の略称を機器名に使う（例 図面'ﾏﾙﾁﾒｰﾀ'→台帳'ﾏﾙﾁ'、
    # '伝送ﾕﾆｯﾄ'→'伝送'、'LUG-T'→'LUG'）。台帳名が PARTS の部分文字列なら同一機器。
    parts_norm = [norm(c) for c in classes if c and len(norm(c)) >= 2]

    def anchored(e):
        key = norm(e['device'] + ('-' + e['no'] if e['no'] else ''))
        cands = _name_aliases(key) | _name_aliases(norm(e['device']))
        for x in _expand_combined(key, my_dev):
            cands |= _name_aliases(x)
        if cands & my_dev:
            return True
        # 部品種別クラスによるアンカー（台帳=記述名 vs 図面=部品種別）
        dev = e.get('device', '')
        if ledger_class_kw and any(kw in dev for kw in ledger_class_kw):
            return True
        # 略称ルール: 台帳の機器名が図面PARTS名の部分文字列なら同一機器（最小長2）
        ndev = norm(dev)
        if len(ndev) >= 2 and any(ndev in pc for pc in parts_norm):
            return True
        # アース: 接地母線(ETバー/L_EARTH)が図面に在れば、ET端点のアース線は採用。
        # ETバーは等電位なので端子順は不問(接続されていれば良い=茂泉様確認)。
        if earth_present and _is_earth_end(e):
            return True
        # 中欠用: 図面に中性線欠相保護(NCV)が在れば中欠用TBは在る標準仕様。
        # 「中欠用線あり⟺NCVあり」を全製番で実測確認。NCV在れば中欠用線を採用。
        if nzs_present and '中欠' in dev:
            return True
        # 盤外由来: R-F(P)/L-F(R)＝盤外/盤間の境界中継コネクタ(標準要素)。
        # 定義上盤外なので図面に対応物は無いが、モデル通り採用(案1・茂泉様確認)。
        if 'F(P)' in dev or 'F(R)' in dev:
            return True
        # 号線でもアンカー: 台帳の色欄/端子欄に号線が入る場合がある(母線/扉配線/盤外電源 等)。
        # 台帳=基本回路名 vs 図面=枝番付き の差を _gousen_anchored で吸収。
        for fld in ('color', 'terminal'):
            if _gousen_anchored(e.get(fld, ''), my_gousen):
                return True
        return False

    def _emit(w):
        ends = w['ends']
        a = ends[0]
        b = ends[1] if len(ends) > 1 else {'color': '', 'place': '', 'device': '', 'no': '', 'terminal': ''}
        return {'gousen': '', 'kind': w['kind'], 'size': w['size'],
                'members': [{'place': e['place'], 'device': e['device'], 'no': e['no'],
                             'terminal': e['terminal']} for e in ends],
                'wires': [{'color': a.get('color', ''),
                           'from': {'place': a['place'], 'device': a['device'], 'no': a['no'], 'terminal': a['terminal']},
                           'to': {'place': b['place'], 'device': b['device'], 'no': b['no'], 'terminal': b['terminal']}}]}

    wires = _parse_harness_wires(harness_paths)
    out = []
    rest = []
    confirmed = set()   # 出力済み(実在確定)機器キー device-no
    for w in wires:
        if any(anchored(e) for e in w['ends']):
            out.append(_emit(w))
            for e in w['ends']:
                confirmed.add(norm(e['device'] + ('-' + e['no'] if e['no'] else '')))
        else:
            rest.append(w)
    # 確定機器の伝播(1パス): 出力済みで実在確定した機器に繋がる残りの台帳線も採用。
    # 例: GL-401 は 52-401 経由の線で出力済み→実在確定。同じ GL-401 の扉配線も採る。
    for w in rest:
        if any(norm(e['device'] + ('-' + e['no'] if e['no'] else '')) in confirmed for e in w['ends']):
            out.append(_emit(w))
    return out


def rule_errors(seq_paths, skel_paths=None, harness_paths=None):
    """ハーネス生成ルールに反する箇所をエラーとして返す（黙って落とさない）。
    現行ルール:
      ・中欠用: 台帳に「中欠用」線が在るなら図面に中性線欠相保護(NCV)が在るはず。
        NCVが無いのに中欠用が在れば矛盾 → エラー。
    戻り: [{'rule','reason','wire'}]。空なら全てルール通り。"""
    skel_paths = skel_paths or []
    _, _, _earth, nzs = _sheet_roster(list(seq_paths) + list(skel_paths))
    errs = []
    for w in _parse_harness_wires(harness_paths):
        devs = [e.get('device', '') for e in w['ends']]
        if any('中欠' in d for d in devs) and not nzs:
            e0 = w['ends'][0]
            e1 = w['ends'][1] if len(w['ends']) > 1 else {}
            errs.append({'rule': '中欠用', 'reason': '台帳に中欠用が在るが図面に中性線欠相保護(NCV)が無い',
                         'wire': f"{e0.get('device')}-{e0.get('no')}:{e0.get('terminal')} <-> "
                                 f"{e1.get('device','')}-{e1.get('no','')}:{e1.get('terminal','')}"})
    return errs


def place_map_from_harness(harness_paths):
    """台帳の場所列(扉/P等)から 機器キー(norm)→場所 を作る（検証時の場所付与に利用）。"""
    pm = {}
    for p in harness_paths or []:
        try:
            rows = list(csv.reader(open(p, encoding='cp932', errors='replace'), delimiter='\t'))
        except Exception:
            continue
        for r in rows:
            c = [x.strip() for x in (r + [''] * 11)[:11]]
            dev, num, place = c[5], c[6], c[4]
            if dev and dev != '*' and place:
                pm[norm(dev + ('-' + num if num else ''))] = place
    return pm
