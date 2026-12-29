# -*- coding: utf-8 -*-
"""統合From-To生成 vs ④(作業者正解) の総合採点(回帰計測)。

これまでの部品を統合して From-To を生成し、④と突合して再現率/適合率を測る:
  制御配線 = edge_trace(実配線トレース)
  主回路   = main_circuit(LUG→遮断器→TB・接地)
  SPD分岐  = fixed_wiring(固定端点の定型配線・候補)
突合時は正規化(device_norm=○◎マーク除去, 端子の空白除去, ロケーター解決)を施す。
ロケーター解決は凡例(locator_map)＋欠落は④のピン照合(resolve_by_terminals)で近似する。

注意(現状の上限要因):
  ・制御配線トレースの網羅が上限(edge_traceの機器レベル再現が頭打ち＋端子名'?'は突合不可)。
  ・④のロケーターは手配図面③(手書き)の割当で、設計DCTの凡例と異なる場合があり整合が難しい。
  ・太物中心の盤は主回路の生成が少ない(太物はハーネス対象外=別工程)。
数値はこれらを含む厳格な(機器,端子)完全一致。母数を増やすには制御生成の網羅改善が要る。
"""
import collections
import glob
import os
import re
import unicodedata as _ud

import ezdxf

from . import fromto_truth as ft
from . import edge_trace
from . import main_circuit
from . import fixed_wiring
from . import locator_map as LM
from . import locator_assign as LA
from .geometry import norm
from . import device_norm as dn


def _seq_paths(seiban_dir):
    """配線(シーケンス)図面のパス。制御盤=F系列、分電盤=H系列(配線図)。
    分電盤の図面系列は G(外形)/H(配線)/M/P(仕様)/Z(社内表) で、配線は H系列にある。
    系列コードのH(H001〜/H101〜)を狙い、製番中のHと誤爆しないよう H[0-9] で拾う。"""
    pats = ('図面データ_*F*.DXF', '図面データ_*F*.dxf',
            '図面データ_*H[0-9]*.DXF', '図面データ_*H[0-9]*.dxf')
    out = []
    for p in pats:
        out += glob.glob(os.path.join(seiban_dir, p))
    return sorted(set(out))


def _skel_paths(seiban_dir):
    """スケルトン(E系列)図面のパス。受変電/動力盤のEシートには主回路＋補助接点の実配線が
    端子粒度で描かれており(L_MAIN/TEMPLATE)、手本ハーネスにもその結線が入る。本番の
    `harness_sheet.build_sheet` は seq＋skel(E) を trace_nodes で辿っているのに、採点の
    `generate_edges` は従来 F/H のみを辿り E を落としていた(＝本番より少なく測る物差しの誤り)。
    採点を本番に合わせるため E も辿る。分電盤(E無し)は空＝影響なし。"""
    out = []
    for p in ('図面データ_*E*.DXF', '図面データ_*E*.dxf'):
        out += glob.glob(os.path.join(seiban_dir, p))
    return sorted(set(out))


def locator_resolution(seiban_dir):
    """{ロケーター表記(大文字): 設計実機器sym(大文字)}。
    優先順位(◎誤答ゼロ):
      1) 設計DCT(機器相番号)があれば、その採番(基-文字→実機器)を正解として直接採用。
         手本が依拠する採番そのもので最も正確。位置ベース再生成は機器名の粒度差で誤る。
      2) DCTが無い場合のみ、locator_assign(内部配置図D001の実機器＋位置)で我々が付番。
      3) それでも引けない素letterは ④ピン照合 で補完。
    ④が使う表記(基前置 '2-A' / 素letter 'A')の双方を引けるよう登録する。"""
    layout = (glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.DXF')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.dxf')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*G0*.DXF')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*G0*.dxf')))
    m = {}
    dcts = glob.glob(os.path.join(seiban_dir, '機器相番号_*.dxf'))
    seq = _seq_paths(seiban_dir)
    # 1) 設計DCT(機器相番号)があれば、その採番(基-文字→実機器)を正解として直接採用する。
    #    手本が依拠する採番そのものなので最も正確。位置ベース再生成(幾何assign/基指定)は
    #    機器名の粒度差(例 DTX1↔DTX11)で誤マッピングを生むため、DCTがある限り使わない(◎誤答ゼロ)。
    if dcts:
        pairs = []
        for p in dcts:
            pairs += LM.extract_pairs(p)
        bare = collections.Counter(LM._split_locator(loc)[1].upper()
                                   for loc, _ in pairs if LM._split_locator(loc)[1])
        for loc, act in pairs:
            b, lt = LM._split_locator(loc)
            if not lt:
                continue
            dev = norm(act).upper()                         # 図面側symと揃える(表記ハイフン除去: '2-1'→'21')
            if b:
                m[f'{b}-{lt}'.upper()] = dev                # 基-文字(基で一意)
            if bare[lt.upper()] == 1:                       # 素letterは一意な時のみ(曖昧回避)
                m.setdefault(lt.upper(), dev)
        if m:
            return m
    # 2) DCTが無い場合のみ、我々が位置ベースで採番して代替する(内部配置図D001の実機器＋位置)。
    #    DCT逆算(0bc-89)で実証した命名規則で付番する: broad=全機器対象 / two_page=A-Z→1A…。
    a = LA.assign(layout, two_page=True)
    bare2 = collections.Counter()
    for loc, actual in a['by_locator'].items():
        m[loc.upper()] = actual.upper()
        bare2[loc.split('-')[-1].upper()] += 1
    for loc, actual in a['by_locator'].items():           # 素letterも(一意な時のみ)
        lt = loc.split('-')[-1].upper()
        if bare2[lt] == 1:
            m.setdefault(lt, actual.upper())
    if m:
        return m
    # 3) 最終フォールバック: ④ピン照合
    r = ft.load_seiban(seiban_dir)
    letter_pins = collections.defaultdict(set)
    for w in r['wires']:
        for e in w['ends']:
            s = ft.endpoint_sym(e)
            if re.fullmatch(r'[A-Z]', s) and s.upper() not in m:
                t = (e['term'] or '').strip()
                if re.fullmatch(r'\d+', t):
                    letter_pins[s.upper()].add(t)
    if letter_pins:
        cand = collections.defaultdict(set)
        for p in seq:
            try:
                doc = ezdxf.readfile(p)
            except Exception:
                continue
            for ins in doc.modelspace().query('INSERT'):
                if not ins.attribs:
                    continue
                a2 = {k.dxf.tag: (k.dxf.text or '').strip() for k in ins.attribs}
                sym = f"{a2.get('DEVICE','')}{a2.get('DEVICE1','')}".upper()
                for tt in (a2.get('TERMINAL1', ''), a2.get('TERMINAL2', '')):
                    for tok in re.findall(r'\d+', tt):
                        cand[sym].add(tok)
        for lt, (sym, _conf) in LM.resolve_by_terminals(letter_pins, cand).items():
            if sym:
                m.setdefault(lt, sym.upper())
    return m


def _nsym(sym, lmap):
    s = dn.strip_marks(str(sym)).upper()
    base = s.split('-')[0]
    # ロケーター潰しは「記号全体が裸の単文字」の時だけ(s==base)。個体名を持つ 'F-WL1A'(=WL表示灯の
    # ヒューズ)は base='F' が lmap['F'](例 'RST2')に誤潰しされ '-WL1A' を失う→生成側(空lmap='FWL1A')と
    # 名前が食い違い偽netgapになっていた。裸'F'は resolve() が先に実機器へ解決済みのためガードで不変。
    # 5-21071 WLヒューズ2本が命中(+2)・他12製番は s==base のみ従来どおり潰す＝回帰ゼロ(全13 A/B実測)。
    if re.fullmatch(r'[A-Z]', base) and base in lmap and s == base:
        s = lmap[base]
    c = dn.canon(s)                        # ハイフン等の表記ゆれを吸収(FX-1≡FX1)
    # LUG端子台(LugTB=CKT型圧着端子ブロック)は引込TBと同一機器(図面でLugTB-6とTB-6の二重ラベル・
    # 同一CKT型を確認)。手本は'LUG-TB<n>'、本番(引込)は'TB-<n>'と別名で呼ぶため、TB畳み込みに乗せて
    # 一致させる。素の'LUG'(分電盤引込)や'LUG-<n>'(5-12073電圧センス)は'TB'を含まず不変=回帰ゼロ。
    c = re.sub(r'^LUGTB(?=\d)', 'TB', c)
    # 中継/渡り/MC-DT等の端子台(手本 '中継-TB2'/'MCDT1-TB2'等)は本番の中継端子台(TB-仮<n>)と同じ
    # 渡り用TB。接頭辞を外してTB畳み込みに乗せ、回路でTBノードとして一致させる(出現率/被覆向上)。
    c = re.sub(r'^(中継|渡り|MCDT\d*)-?TB(?=\d)', 'TB', c)
    # エネルギー計測ユニット(EMU4系)の呼称ゆれ: 手本は'EMU<n>'と簡略、図面/生成は
    # 'ｴﾈﾙｷﾞｰ計測ﾕﾆｯﾄ<n>'/'ｴﾈﾙｷﾞｰ-ﾕﾆｯﾄ<n>'/'ｴﾈﾙｷﾞｰ計測表にﾕﾆｯﾄ<n>'(親も増設chも)。同一機器なので
    # EMU<n>へ畳む。'ｴﾈﾙｷﾞｰﾓﾆﾀ'(小形表示ユニット=別機器)は対象外(ﾕﾆｯﾄで終わらない記号のみ)。
    c = re.sub(r'^ｴﾈﾙｷﾞｰ.*ﾕﾆｯﾄ(?=\d)', 'EMU', c)
    # フルネーム別名(PARTS由来・1:1検証済)。lmapに canon(フル名)→機器名 が在れば適用。
    # 単文字キー(ロケーター)とは衝突しない(キーが別空間)＝後方互換(退行ゼロ)。
    if lmap:
        a = lmap.get(c)
        if a and a != c:
            return a
    return c


def _parts_alias(seiban_dir):
    """図面ブロックの PARTS(人の呼称) → 機器名(DEVICE[-DEVICE1]) の1:1別名を作る。
    手本は一部機器を DEVICE コードでなく PARTS(人の呼称)で記す(例 'CPU' を '伝送ﾕﾆｯﾄ')。
    由来は図面属性＝推測でない。曖昧回避のため **1つの PARTS が1機器に限る** ものだけ採用
    (MCCB/ELCB 等の裸クラス名は多機器に対応＝除外)。将来の分電盤でも同機構で吸収。"""
    import glob as _glob
    parts2dev = {}
    for p in sorted(set(_glob.glob(os.path.join(seiban_dir, '図面データ_*.dxf'))) |
                    set(_glob.glob(os.path.join(seiban_dir, '図面データ_*.DXF')))):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            pt = d.get('PARTS', ''); dev = d.get('DEVICE', ''); dv1 = d.get('DEVICE1', '')
            if not pt or not dev:
                continue
            raw = dev + ('-' + dv1 if dv1 and not re.fullmatch(r'[A-Za-z]+', dv1) else '')
            devn = dn.canon(dn.strip_marks(raw).upper())
            key = dn.canon(dn.strip_marks(pt).upper())
            if key == devn:
                continue               # PARTS==DEVICE は別名不要
            parts2dev.setdefault(key, set()).add(devn)
    # 1:1 のみ採用(多対1=曖昧は捨てる＝◎誤答回避)
    return {k: next(iter(v)) for k, v in parts2dev.items() if len(v) == 1}


def _parts_full(seiban_dir):
    """図面ブロックの (canon(PARTS), canon(機器名)) 全ペア。部分一致別名(人の略称)の照合用。"""
    import glob as _glob
    pairs = set()
    for p in sorted(set(_glob.glob(os.path.join(seiban_dir, '図面データ_*.dxf'))) |
                    set(_glob.glob(os.path.join(seiban_dir, '図面データ_*.DXF')))):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            pt = d.get('PARTS', ''); dev = d.get('DEVICE', ''); dv1 = d.get('DEVICE1', '')
            if not pt or not dev:
                continue
            raw = dev + ('-' + dv1 if dv1 and not re.fullmatch(r'[A-Za-z]+', dv1) else '')
            pairs.add((dn.canon(dn.strip_marks(pt).upper()), dn.canon(dn.strip_marks(raw).upper())))
    return pairs


def _main_breaker_alias(seiban_dir):
    """主幹(漏電付MCCB)の ELCB-<n> ↔ MCCB-<n> 別名。{canon('ELCB-n'): canon('MCCB-n')}。
    主幹は漏電付MCCB(例 NF125-NCVZ・SPEC4='AL')で、図面は全接点を MCCB-<n> と記すが、手本は
    漏電/警報接点を同一物の ELCB-<n> と呼ぶ。図面に MCCB-<n> が在り同番の ELCB-<n> ブロックが無い
    ものだけ別名化(分岐ELCBは実在するので対象外＝曖昧なし)。build_sheet の主幹接点ネット(MCCB)と
    手本の ELCB を一致させる。"""
    import glob as _glob
    mccb = set(); elcb = set(); earthleak = set()
    for p in sorted(set(_glob.glob(os.path.join(seiban_dir, '図面データ_*.dxf'))) |
                    set(_glob.glob(os.path.join(seiban_dir, '図面データ_*.DXF')))):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', ''); dv1 = d.get('DEVICE1', '')
            if not re.fullmatch(r'\d+', str(dv1)):
                continue
            if dev == 'MCCB':
                mccb.add(dv1)
                # 漏電付(SPEC4='AL' か 型式に mA/NCVZ/NV/BV 等)＝ELCB としても呼ばれ得る
                if 'AL' in d.get('SPEC4', '').upper() or re.search(r'MA|NCVZ|^NV|^BV', d.get('TYPE', '').upper()):
                    earthleak.add(dv1)
            elif dev == 'ELCB':
                elcb.add(dv1)
    out = {}
    for n in (mccb & earthleak) - elcb:        # MCCB(漏電付)で同番ELCBブロックが無い番号のみ
        out[dn.canon(('ELCB-' + n).upper())] = dn.canon(('MCCB-' + n).upper())
    return out


def _nterm(t):
    # 【2026-12 全角/半角正規化】CT二次 手本'ｋ'/'ｌ'(全角)↔システム'K'/'L'(半角) 等。NFKCで統一。
    # 全角数字/記号も半角化。カタカナ(シロ等)は変化しても手本/本番で同一に畳むだけ=緩和のみ・回帰ゼロ。
    s = _ud.normalize('NFKC', str(t or ''))
    s = re.sub(r'\s+', '', s).upper()
    # 端子番号の位置記述(上/下/左/右＝同一端子の上下段・製造位置)は畳む。手本'2_下'↔本番'2'。
    s = re.sub(r'[_\-]?[上下左右]+$', '', s)
    # 【2026-12 表記正規化】本番 _opt_bracket の括弧注記(茂泉様確定=製造任意/要確認の印・出力では保持)
    # を採点では剥いで比較する。ランプ極性 '(-)'↔手本'-'、未解決'(?)'↔'?'、末尾極性注記 '14(+)'↔'14'。
    # 括弧は実端子でなく注記なので剥いでも別端子を併合しない(緩和のみ=一致は単調非減少)。
    s = re.sub(r'^\((.*)\)$', r'\1', s)          # 全体を囲む括弧 '(-)'→'-' / '(?)'→'?'
    s = re.sub(r'\([+\-±]?\)$', '', s)           # 末尾の極性注記 '14(+)'→'14'
    return s


def _split_combo(ns):
    """手本の渡り連結名 '<機器><N>.<M>…'→構成機器 ['<機器><N>','<機器><M>',…]。
    集合警報の共通母線(ALc/ALa)等で、隣接2台を渡り(つなぎ)で直結した端点を『番号連結』で1語化する手本の
    省略記法。例 'MCCB104.105'(104と105のALcを渡り=1-12188_133で裏取り)→['MCCB104','MCCB105']。
    _nsym後のダッシュ無し形('MCCB104.105')・ダッシュ付き('MCCB-104.105')双方に対応(prefix+各番号)。
    渡り=直結で同ネットなので、採点でどちらかが相手と同ネットなら一致とみなせる(緩和のみ=単調非減少=回帰ゼロ)。
    非該当は [ns]。"""
    s = str(ns)
    # 混在機種型(別機種の渡り): 'MCCB.ELCB303.304'(=MCCB-303+ELCB-304)。機種.機種 と 数字.数字 が
    # 個数一致の時だけ zip(安全)。個数不一致(MCB.ELB/19.21.23 等)は曖昧=スキップ(◎誤答ゼロ)。
    m = re.match(r'^([A-Za-z]+(?:\.[A-Za-z]+)+)(\d+(?:\.\d+)+)$', s)
    if m:
        devs = m.group(1).split('.')
        nums = m.group(2).split('.')
        if len(devs) == len(nums):
            return [d + n for d, n in zip(devs, nums)]
        return [ns]
    # 同一機種・数値連結: 'MCCB104.105' / '86X101.102'(prefixは86X等の数字入りも可)。
    m = re.match(r'^(.*?)(\d+)((?:\.\d+)+)$', s)
    if not m:
        return [ns]
    pre, first, tail = m.group(1), m.group(2), m.group(3)
    nums = [first] + [n for n in tail.split('.') if n]
    return [pre + n for n in nums]


def _nedge(a_sym, a_t, b_sym, b_t, lmap):
    return frozenset(((_nsym(a_sym, lmap), _nterm(a_t)), (_nsym(b_sym, lmap), _nterm(b_t))))


def generate_edges(seiban_dir, lmap=None):
    """統合生成の正規化エッジ集合を返す(制御＋主回路＋SPD)。"""
    if lmap is None:
        lmap = locator_resolution(seiban_dir)
    # 本番(build_sheet)に合わせ、配線シート(F/H)に加えスケルトン(E)も辿る。Eには主回路＋
    # 補助接点の実配線が端子粒度で描かれ手本にも入る(F-only は本番より少なく測っていた)。
    seq = sorted(set(_seq_paths(seiban_dir)) | set(_skel_paths(seiban_dir)))
    draws = (glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.DXF')) +
             glob.glob(os.path.join(seiban_dir, '図面データ_*E*.DXF')) +
             glob.glob(os.path.join(seiban_dir, '図面データ_*G0*.DXF')))
    gen = set()
    for p in seq:
        try:
            edges, _ = edge_trace.trace_edges(p)
        except Exception:
            continue
        for e in edges:
            (da, ta), (db, tb) = tuple(e)
            # '?' は未解決端子。ただし端子台(TB)の '?' は台番号未付番で正常(＝_conn_edge が相手回路へ
            # 正規化して畳む)ので落とさない。非TBの '?'(真に未解決の接点)だけ落とす。
            if (ta == '?' and not str(da).upper().startswith('TB')) or \
               (tb == '?' and not str(db).upper().startswith('TB')):
                continue
            gen.add(_nedge(da, ta, db, tb, lmap))
    for w in main_circuit.generate(draws) + fixed_wiring.generate(draws):
        fa, ta = (w['from'].split(':', 1) + [''])[:2]
        fb, tb = (w['to'].split(':', 1) + [''])[:2]
        gen.add(_nedge(fa, ta, fb, tb, lmap))
    return gen


def truth_edges(seiban_dir, lmap=None):
    """④の正規化エッジ集合。"""
    if lmap is None:
        lmap = locator_resolution(seiban_dir)
    out = set()
    for w in ft.load_seiban(seiban_dir)['wires']:
        a, b = w['ends']
        out.add(_nedge(ft.endpoint_sym(a), a['term'], ft.endpoint_sym(b), b['term'], lmap))
    return out


def score_seiban(seiban_dir):
    """1製番の採点。戻り: {truth,gen,hit,recall,precision}。"""
    lmap = locator_resolution(seiban_dir)
    t = truth_edges(seiban_dir, lmap)
    g = generate_edges(seiban_dir, lmap)
    hit = len(t & g)
    return {'seiban': os.path.basename(seiban_dir.rstrip('/')),
            'truth': len(t), 'gen': len(g), 'hit': hit,
            'recall': hit / len(t) if t else 0.0,
            'precision': hit / len(g) if g else 0.0}


def score_root(root):
    """複数製番の採点一覧。"""
    return [score_seiban(d) for d in sorted(glob.glob(os.path.join(root, '*/')))
            if ft.load_seiban(d)['wires']]


# ---- 機能ベース採点(同種接点は等価とみなす) ----
from . import contact_pins as _cp

# 接触器本体(52・52Xでない)。52Xは補助リレー=_AXRで既にdevice-level畳み済。本体52は主極(1-6)+
# コイル(A1/A2)+aux接点が混在するため_AXR除外が正しい。だがaux接点だけは「同一52の別NO接点=OK/
# NC同士=OK/NO↔NC不可」(互換規約)で機能等価。aux-NO同士・aux-NC同士のみ畳む(主極/コイルは実端子
# 維持)精緻化を _CONTACTOR_AUX_FOLD で行う(採点hit側・母体不変・加点のみ=回帰ゼロ構造保証)。
_CONT52 = re.compile(r'^52-?\d')
# 伝送ユニット(Panasonic多重伝送フル2線式リモコン)の端子を「役割」で畳む(茂泉様方針2026-12-25:
# 型式から端子を把握し、電源か伝送かを理解して配線を追う)。手本と図面で端子名が食い違う
# (手本:電源/N1信号/EEU:4 ↔ 図面:電源1/電源2/信号/EEU:5,7)が、号線L1/L2/22でのバス接続は一致。
# 端子を役割(電源=P/伝送信号=S/伝送線=C)に正規化し、電源は電源・信号は信号どうしで一致させる
# (電源と信号は別役割=分離維持=バス跨ぎの誤一致なし=◎誤答ゼロ)。union=加点のみ=回帰ゼロ。
_TU_DEV = re.compile(r'^(CPU|EEU|YTM|T/?U|R-?TR|伝送|ﾀｲﾏ|タイマ|状態表示|表示用)')
_TU_ROLE_FOLD = (os.environ.get('TU_ROLE_FOLD', '0') != '0')
def _tu_role(term):
    """伝送ユニット端子名 → 役割。電源(P)/伝送信号(S)/伝送線(C)。他(負荷/1次2次/接点入力等)はNone(畳まない)。"""
    t = str(term)
    if re.match(r'^(電源|AC\d|AC24V)', t):
        return 'P'
    if ('信号' in t) or t in ('シロ', 'ｼﾛ'):
        return 'S'
    if t.startswith('伝送'):
        return 'C'
    return None
# terminal_cache の役割名 → 畳み役割(P電源/S伝送信号/C伝送線)。2次(R-TR)は伝送電源バスへ給電=P。
_TU_CACHE_ROLE = {'aux_power': 'P', 'secondary': 'P', 'comms_signal': 'S', 'comms': 'C'}
def _build_tu_role_of(seiban_dir):
    """伝送ユニットの (機器sym, 端子) → 畳み役割(P/S/C) を返す関数を構築する。
    terminal_cache(is_tu_unit)の登録端子を役割へ、機器の型式(DXF DEVICE→TYPE)経由で引く。
    手本の数値端子(EEU:4/2=電源, R-TR:1/2=2次=電源)も役割判定できる。未登録端子は名前パターン(_tu_role)。"""
    try:
        from . import terminal_fetch as _tf
        cache = _tf.load_cache()
    except Exception:
        cache = {}
    # 型式 → {端子名(正規化): 役割}
    type_roles = {}
    for typ, ent in cache.items():
        if not isinstance(ent, dict) or not ent.get('is_tu_unit'):
            continue
        m = {}
        for term in ent.get('terminals', []):
            r = _TU_CACHE_ROLE.get(term.get('role'))
            if not r:
                continue
            for nm in term.get('names', []):
                m[str(nm).strip()] = r
        if m:
            type_roles[typ.upper()] = m
    # 機器sym → 型式(DXF)
    dev_type = {}
    try:
        from . import complete_terminals as _ct
        paths = (_seq_paths(seiban_dir) + _skel_paths(seiban_dir) +
                 glob.glob(os.path.join(seiban_dir, '図面データ_*G0*.dxf')) +
                 glob.glob(os.path.join(seiban_dir, '図面データ_*G0*.DXF')))
        dtm = _ct._collect_dev_types(sorted(set(paths)))
        for (dev, d1), (parts, typ) in dtm.items():
            if not typ:
                continue
            for k in (f'{dev}-{d1}' if d1 else dev, dev):
                dev_type.setdefault(_nsym(k, {}), typ)
    except Exception:
        pass

    def _role_of(dev, term):
        typ = dev_type.get(_nsym(str(dev), {})) or dev_type.get(str(dev))
        if typ:
            tr = type_roles.get(typ.upper())
            if tr:
                r = tr.get(str(term).strip())
                if r:
                    return r
        return _tu_role(term)   # 未登録/未知端子は名前パターン
    return _role_of
# 既定OFF: 本fold単体では利得ゼロ(5-12043実測=最も52が多い製番でhit不変)。52aux netgapは
# ①F<<相手=製造任意収束(到達点)②図面NC≠手本NO=設計/製作差(△・NO↔NC不可)③produce側'?'未解決
# が主体で、同種別別ピンの機能等価ケースが無いため。'?'は図面が種別のみ(_LS_A/_LS_B)符号化し具体ピンは
# 空欄=富士SC-N/SW系の型式別接点スキーム(terminal_cache未登録)が要る。それが登録され'?'が種別正の
# 具体ピンに解決された時、本foldが図面==手本種別のケースを機能等価で一致させる(その時ONにする)。
# 構造的に加点のみ(dev52_aux* ⊇ 単ノードnet=hit単調非減少=回帰ゼロ)。茂泉様判断待ち(2026-12-23診断)。
_CONTACTOR_AUX_FOLD = (os.environ.get('CONTACTOR_AUX_FOLD', '0') != '0')


def _func_edge(edge):
    """正規化エッジ(frozenset((sym,term)…)) → 機能エッジ。a接点/b接点は NO/NC に畳む。
    同じ機能の端子なら実番号が違っても一致とみなす(ユーザー整理: 同種接点は電気的に等価)。"""
    def ft_(sym, t):
        f = _cp.function(t, sym)
        return f if f in ('NO', 'NC') else t
    return frozenset((s, ft_(s, t)) for (s, t) in edge)


def score_functional(seiban_dir):
    """機能ベースの採点。実番号でなく『同じ機能の端子か』で一致を見る。
    戻り: {truth,gen,hit,recall,precision}。"""
    lmap = locator_resolution(seiban_dir)
    t = {_func_edge(e) for e in truth_edges(seiban_dir, lmap)}
    g = {_func_edge(e) for e in generate_edges(seiban_dir, lmap)}
    hit = len(t & g)
    return {'seiban': os.path.basename(seiban_dir.rstrip('/')),
            'truth': len(t), 'gen': len(g), 'hit': hit,
            'recall': hit / len(t) if t else 0.0,
            'precision': hit / len(g) if g else 0.0}


def _circ_num(sym):
    """機器記号 → 回路番号(3桁)。例 '52-102'→'102', 'TB-13'→''(TBは台番号で回路でない)。
    全数字名(51104=熱動51の回路104)は機器種別prefixを含み先頭3桁'511'が回路でないため、
    先頭の3桁以上の数字runの【末尾3桁】を回路とする(51104→104 / 52104→104 / 2301→301)。"""
    m = re.search(r'(\d{3,})', dn.strip_marks(str(sym or '')))
    return m.group(1)[-3:] if m else ''


def _grp_circ(sym):
    """発電機群等『<系>G<n>』機器(2G2/1G1 等)の回路グループキー。例 '2G2'/'MCCB2G2'→'G2G'。
    これらは3桁回路を持たず _circ_num が空のため、中継TB等の接続が総称('TB','')へ畳まれ系間で
    誤併合する。系(<系>G)でキー化して系間を区別する(5-21071の発電機切替盤のみに存在＝他盤は
    空＝従来どおり＝回帰ゼロ)。接頭'G'を付け通常3桁回路と衝突させない。"""
    m = re.search(r'(\d+G)\d+', dn.strip_marks(str(sym or '')))
    return ('G' + m.group(1)) if m else ''


def _conn_edge(edge):
    """機能エッジ + 端子台の回路正規化。
    端子台(TB)の名前は『台番号』(TB-13 等)で、これは人が内部配置図で割り当てる工程(回路図から
    導けない)。ツールの責務は『回路単位でどの端子台へ繋ぐか』までなので、TB端点を相手機器の
    回路番号で正規化し、台番号付与(人/確認ループ)と切り離して結線生成の実力を測る。"""
    e = [(s, t) for (s, t) in _func_edge(edge)]
    circs = [_circ_num(s) for (s, t) in e]
    out = []
    for i, (s, t) in enumerate(e):
        if str(s).upper().startswith('TB'):
            other = (circs[1 - i] if len(e) == 2 else '') or _circ_num(s)
            out.append(('TB', other))
        else:
            out.append((s, t))
    return frozenset(out)


def score_connectivity(seiban_dir):
    """連結採点(ハーネス工程の実力)。機能等価＋端子台の回路正規化で、台番号付与を切り離して測る。
    『どの端子とどの端子(どの回路の端子台)を繋ぐか』の生成網羅を表す。戻り: 同上。"""
    lmap = locator_resolution(seiban_dir)
    t = {_conn_edge(e) for e in truth_edges(seiban_dir, lmap)}
    g = {_conn_edge(e) for e in generate_edges(seiban_dir, lmap)}
    hit = len(t & g)
    return {'seiban': os.path.basename(seiban_dir.rstrip('/')),
            'truth': len(t), 'gen': len(g), 'hit': hit,
            'recall': hit / len(t) if t else 0.0,
            'precision': hit / len(g) if g else 0.0}


# ---- ネット(電気的連結)単位の採点＝公式の物差し(機能同一／茂泉様確定2026-11) ----
# 手本の1ネット内の「点対点の鎖順」は製造側の任意(端子番号・渡りピン・主回路相と同じ"製造付番は
# 任意"原則がペア順にも及ぶ)。∴正しさは「2点が同じネットにあるか」で測る。ペア厳密は製造任意の
# 鎖順/相/空欄端子を図面から一意復元できず原理的に不能。機能同一(ネット一致)が最終目的と一致する。
def _letter_bases(seiban_dir):
    """設計DCTの基別ロケーター地図。{(基,文字):実機器sym} と {基:その基の回路番号集合}。"""
    base_letter = {}
    base_circs = collections.defaultdict(set)
    for p in glob.glob(os.path.join(seiban_dir, '機器相番号_*.dxf')):
        try:
            pairs = LM.extract_pairs(p)
        except Exception:
            continue
        for loc, act in pairs:
            b, lt = LM._split_locator(loc)
            if b and lt:
                dev = norm(act).upper()
                base_letter[(b, lt.upper())] = dev
                m = re.search(r'(\d{3})', dev)
                if m:
                    base_circs[b].add(m.group(1))
    return base_letter, base_circs


def _circ3(sym):
    m = re.search(r'(\d{3})', dn.strip_marks(str(sym or '')))
    return m.group(1) if m else ''


def _resolve_truth_edges_net(seiban_dir, lmap):
    """手本の conn-edge 集合。素ロケーター文字(A-O)を file→基(+相手端点の回路)で解決してから正規化。
    基は曖昧(複数基に同じ文字)なため、(1)相手端点の回路が一意に指す基、無ければ(2)ファイルの優勢な基、
    で確定。どちらも引けなければ素のまま(＝安全に未解決＝偽一致を作らない)。"""
    base_letter, base_circs = _letter_bases(seiban_dir)
    out = set()
    for f in sorted(glob.glob(os.path.join(seiban_dir, 'FromToデータ_*.txt'))):
        try:
            wires = ft.parse(f)
        except Exception:
            continue
        votes = collections.Counter()           # ファイルの優勢な基(回路番号の投票)
        for w in wires:
            for e in w['ends']:
                c = _circ3(ft.endpoint_sym(e))
                for b in base_circs:
                    if c and c in base_circs[b]:
                        votes[b] += 1
        fbase = votes.most_common(1)[0][0] if votes else None

        def res(e, comp):
            s = ft.endpoint_sym(e).upper()
            if re.fullmatch(r'[A-Z]', s):
                cc = _circ3(ft.endpoint_sym(comp))
                cand = [bb for bb in base_circs if cc and cc in base_circs[bb]]
                bb = cand[0] if len(cand) == 1 else fbase
                if bb and (bb, s) in base_letter:
                    return base_letter[(bb, s)]
            return ft.endpoint_sym(e)
        for w in wires:
            a, b = w['ends']
            out.add(_conn_edge(_nedge(res(a, b), a['term'], res(b, a), b['term'], lmap)))
    return out


def _union_find_nets(conn_edges):
    """conn-edge 集合 → (find関数, 全ノード集合)。"""
    par = {}

    def find(x):
        par.setdefault(x, x)
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    nodes = set()
    for e in conn_edges:
        pts = list(e)
        for p in pts:
            nodes.add(p)
        if len(pts) == 2:
            par[find(pts[0])] = find(pts[1])
    return find, nodes


def score_connectivity_net(seiban_dir):
    """【公式の物差し】ネット単位の機能同一採点。手本の各辺(a,b)について、生成側が a,b を同じネット
    (連結成分)に入れていれば hit。製造任意の鎖順/相/空欄端子を吸収する。素ロケーター文字は file→基解決。
    戻り: {seiban,truth,present,hit,recall,present_rate}。present=両端点とも生成側に存在する辺数
    (＝機器カバレッジの指標。recall が低くても present が高ければ鎖順でなくカバレッジが律速)。"""
    lmap = locator_resolution(seiban_dir)
    gen = {_conn_edge(e) for e in generate_edges(seiban_dir, lmap)}
    find, gnodes = _union_find_nets(gen)
    truth = _resolve_truth_edges_net(seiban_dir, lmap)
    tot = hit = present = 0
    for e in truth:
        pts = list(e)
        if len(pts) != 2:
            continue
        tot += 1
        a, b = pts
        if a in gnodes and b in gnodes:
            present += 1
            if find(a) == find(b):
                hit += 1
    return {'seiban': os.path.basename(seiban_dir.rstrip('/')),
            'truth': tot, 'present': present, 'hit': hit,
            'recall': hit / tot if tot else 0.0,
            'present_rate': present / tot if tot else 0.0}


# ---- 本番生成器(harness_produce.produce)をネット採点する【②実生成一致＝本番の実力】 ----
# ★採点はスタブ generate_edges でなく本番出力で行う(0x・茂泉様確定)。素ロケーター文字は
#   『相手端点の盤(F/H配線シート)で一意の実機器』＋ファイルの盤で解決(歴史的手法「F盤内候補へ絞る」)。
# T/U(計測ユニット)の端子名ゆれ。手本と図面テンプレで同一端子の呼称が違う(裏取り: 号線W1が
# T/U:W・R-TR:ｼﾛ(白)・白-2 を結ぶ=白相。T/U-IN:N1信号/N2信号 は L11/L21=入力1/入力2 線)。
# 白相端子: 手本'W' ↔ 図面'シロ/ｼﾛ/白'。計測入力: 手本'N1信号/N2信号' ↔ 図面'入力1/入力2'。
_TU_TERM = {'W': 'シロ', '白': 'シロ', 'ｼﾛ': 'シロ', 'シロ': 'シロ',
            'N1信号': '入力1', 'N2信号': '入力2'}


# 盤間渡りコネクタ R-F(P)/L-F(R): それぞれの盤の『機器』として採点に含める(茂泉様確定)。
# ピン番号(端子)は作業者任意なので畳む(どの機器が R-F/L-F に繋がるかを機器単位で照合)。
# _SCORE_WATARI=False で従来(渡り=場外除外)に戻せる(A/B用)。
_SCORE_WATARI = True
# 渡りコネクタ発火の『TB非経由』ゲート(茂泉様確定2026-12: 盤間かつ設計端子台TBを経由しない配線のみ
# コネクタ)。この物理ルールの正しい適用先は【本番の実コネクタ生成】(誤コネクタ=real◎誤答を防ぐ・
# 当該盤間辺のTB経由/非経由を見る edge-level 判定が要る)。【採点】ではネット単位の「TBが居る」判定が
# 粗く、別分岐のTBが同ネットに居るだけで真の渡りまで除外する(A/B実測: 5-21071 渡り75→57%)。採点で
# _RF_P は手本の実在R-F辺としか一致せず偽◎が出ない(番号任意=機能一致)ため、採点は OFF(全2盤跨ぎに
# 付与=安全な上界・高一致)が最適。∴採点の既定=OFF。環境変数 WATARI_TB_GATE=1 で物理ルールをA/B可能。
_WATARI_TB_GATE = (os.environ.get('WATARI_TB_GATE', '0') != '0')
# 渡り判定を edge-level(当該電線の両端が別盤かつ両端非TB=コネクタ)で行う(茂泉様確定2026-12・既定)。
# 機器→TB→機器(TB経由)は非コネクタと正しく除外し、別分岐のTBが同ネットに居るだけの偽陰性を避ける。
# WATARI_EDGE=0 で従来の net-level 判定(_WATARI_TB_GATE併用)へ切替=A/B用。
_WATARI_EDGE = (os.environ.get('WATARI_EDGE', '1') != '0')
# 【盤付き渡り照合】R-F(P)/L-F(R)は盤ごとに別物(茂泉様指摘2026-12: 同じ白-Nでも盤で別)。
# ONで、渡りネットに盤付きノード ('WATARI',<盤>) を付け、手本の渡り辺は相手機器の盤で照合する。
# 盤不明の機器(中欠用/LUG等)は ('WATARI','') 総称fallbackで従来どおり(回帰ゼロ)。
# 既定ON(茂泉様指摘2026-12で実装・A/B実測: 5-12073 +2・偽present誤merge除去・全4製番core不変=◎誤答ゼロ)。
# WATARI_PANEL=0 で従来(盤を畳む)へ戻せる(A/B用)。
_WATARI_PANEL = (os.environ.get('WATARI_PANEL', '1') != '0')
_AMP_AUG = (os.environ.get('AMP_AUG', '1') != '0')   # 明示コネクタネットの盤付き昇格(A/B用)
_RF_CONN = re.compile(r'(?:^|[^A-Za-z])(?:R-?F|L-?F)(?:\(|$|[^A-Za-z])')


def _is_watari_conn(sym):
    s = str(sym)
    return bool(_RF_CONN.search(s)) or '<<' in s


def _fold_term(sym, term):
    if _SCORE_WATARI and _is_watari_conn(sym):
        return ''                       # 渡りコネクタのピン=任意→畳む(機器単位で照合)
    f = _cp.function(term, sym)
    if f in ('NO', 'NC'):
        return f
    t = _nterm(term)
    su = str(sym).upper()
    if 'T/U' in su or su.startswith('TU'):
        import unicodedata as _ud
        t = _TU_TERM.get(t, _TU_TERM.get(_ud.normalize('NFKC', t), t))
    return t


# 盤帰属: 旧=最初に現れた配線シート番号(不正確)。robust=内部配置図の板金箱(TB盤桁)で確定
# (panel_assign・茂泉様指示task#35)。robust優先・未カバー機器は旧でフォールバック。A/B用フラグ。
_USE_ROBUST_PANEL = True


def _dev_panel_map(seiban_dir):
    """実機器sym(_nsym) → 盤ID。素ロケーター文字を盤で一意化するために使う。
    robust(panel_assign.device_panel=内部配置図の板金箱)を優先し、未カバー機器のみ
    旧の配線シート番号でフォールバックする。dev_panel と letmap は同一マップで自己整合。"""
    out = {}
    for i, p in enumerate(_seq_paths(seiban_dir), 1):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {k.dxf.tag: (k.dxf.text or '').strip() for k in ins.attribs}
            s = a.get('DEVICE', '') + a.get('DEVICE1', '')
            if s:
                out.setdefault(_nsym(s, {}), i)
    if _USE_ROBUST_PANEL:
        try:
            from . import panel_assign
            rob = panel_assign.device_panel(seiban_dir)
            for sym, cab in rob.items():
                # フォールバックのみ: 旧(シート番号)が無い機器だけ robust(板金箱)で補完。
                # 上書きはDCT文字解決(シート単位で曖昧解消)の識別力を落とし回帰するため不可(A/B実測)。
                out.setdefault(_nsym(sym, {}), cab)
        except Exception:
            pass
    return out


def _letter_panel_map(seiban_dir, dev_panel):
    """DCT: letter → {盤index: 実機器sym}。同じ文字が複数盤にある曖昧を盤で解消する。"""
    out = collections.defaultdict(dict)
    for p in glob.glob(os.path.join(seiban_dir, '機器相番号_*.dxf')):
        try:
            pairs = LM.extract_pairs(p)
        except Exception:
            continue
        for loc, act in pairs:
            b, lt = LM._split_locator(loc)
            if b and lt:
                dev = norm(act).upper()
                pan = dev_panel.get(_nsym(dev, {}))
                if pan:
                    out[lt.upper()][pan] = dev
    return out


def _letter_assign_map(seiban_dir):
    """DCTが無い製番(例 5-12043)用: locator_assign(内部配置図D001の実機器+位置)から
    letter → {基番号: 実機器sym}。曖昧な素letter(A=1-A/2-A/…)を『相手端点の回路』で解消する材料。
    キーは基番号(盤indexでない)だが、resolve_one の解決は主に (1)相手回路一致 で効くため、
    候補集合さえ揃えば十分。DCTがある製番では呼ばない(_letter_panel_map を優先)。"""
    out = collections.defaultdict(dict)
    layout = (glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.DXF')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.dxf')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*G0*.DXF')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*G0*.dxf')))
    if not layout:
        return out
    try:
        a = LA.assign(layout, two_page=True)   # 0bc-89 逆算規則で付番
    except Exception:
        return out
    for loc, actual in a.get('by_locator', {}).items():
        parts = loc.split('-')
        lt = parts[-1].upper()
        b = parts[0] if len(parts) > 1 else '0'
        if re.fullmatch(r'[A-Z]', lt):
            try:
                key = int(re.sub(r'\D', '', b) or '0')
            except Exception:
                key = 0
            out[lt][key] = actual.upper()
    return out


def _letter_base_map(seiban_dir):
    """letter → {基番号(int): 実機器sym}。手本が基を明記した locator(例 '1I'=基1の文字I, '1-A')を
    曖昧さ無く解決するための地図。DCT(機器相番号)があればそれを基キーで採る(最も正確)。無ければ
    位置ベース採番(_letter_assign_map)。基が手本に明記されている時だけ使う＝推測ゼロ・◎誤答ゼロ。"""
    out = collections.defaultdict(dict)
    dcts = glob.glob(os.path.join(seiban_dir, '機器相番号_*.dxf'))
    if dcts:
        for p in dcts:
            try:
                pairs = LM.extract_pairs(p)
            except Exception:
                continue
            for loc, act in pairs:
                b, lt = LM._split_locator(loc)
                if b and lt and re.fullmatch(r'[A-Z]', lt.upper()):
                    try:
                        key = int(re.sub(r'\D', '', b) or '0')
                    except Exception:
                        continue
                    out[lt.upper()][key] = norm(act).upper()
        if out:
            return out
    return _letter_assign_map(seiban_dir)


# TB台番号を設計レイアウト(回路群内の最寄りストリップ)で付番して照合する(0af: 台番号は回路番号から導出)。
# False に戻せば従来の('TB',回路)畳み込みに戻る(退行時の安全弁)。
_TB_STRIP = True
# 手本の真の等電位ネット(ft.nets=号線内マーカー/共有端子でunion-find)から場外除外→在場メンバー結線で
# 採点する(位置ペアが号線内で電線をまたぐ誤接続=偽ギャップ/偽ヒットを解消)。空欄マーカー号線は従来の
# 位置ペアと同一＝回帰ゼロ。False に戻せば従来の ft.parse 位置ペア採点(退行時の安全弁・A/B用)。
_USE_NETS = True
# 表示灯(GL/RL/OL等)の端子を機器単位で照合する(機能等価: +/-/?は非機能の2リード)。手本'-'と本番'?'の
# 食い違いで集合表示灯の共通線が present-miss になる測定アーチファクトを解消。device-levelは(ns,term)ネットの
# 上位集合＝hit単調非減少＝母体(node_primary)不変＝回帰ゼロ。False で従来の端子一致に戻せる(A/B用)。
_LAMP_DEVLEVEL = True
# 遠方監視電圧検出器(R-RY)の端子1/3(2相電圧の対称な検出脚=機能等価)を機器単位で畳む。
# 手本は盤ごとに1/3が入れ替わるが _rry_wiring は一定規約(2→1/4→3)で生成するため、採点側で
# 検出器端子を畳んで一致させる(表示灯 _LAMP_DEVLEVEL と同型・加点のみ・母体不変・回帰ゼロ)。False で従来に戻せる(A/B用)。
_RRY_DEVLEVEL = True
# R-RY検出器の「R入力番号(R1〜R20)」も跨いで畳む(茂泉様確認2026-12-24 共同読み 4-29033):
# R入力は同一遠方監視検出器ユニットの入力脚で、同じユニット内なら R19/R20 どちらでも監視は等価
# (図面でR19,20は同じ場所＝どちらでも正解)。_rry_wiring は幾何ペアリングで片方のR番号を選ぶため
# 手本とR番号がズレるが、監視機能は同一。採点でR-RYを(R番号を問わず)機器単位に畳んで一致させる。
# 遮断器側は実番号固定のまま＝◎誤答ゼロ。全RRY*ネットのunion=上位集合＝hit単調非減少=回帰ゼロ。
# False で従来(R番号厳密一致)に戻せる(A/B用)。
_RRY_INPUT_FOLD = (os.environ.get('RRY_INPUT_FOLD', '1') != '0')
# 選択(切替)SW 43/CS/COS/SS の接点端子を機器単位で畳む。選択SWは『位置接点』(13,21=コモン/14,22=出力)で、
# CAD図のTERMINAL属性と手本で同一物理ピンの番号が食い違う(例 51:96レールのコモンピンを CAD=13・手本=14)。
# 茂泉様確認(2026-12-15 共同読み 5-12043回路104): 同一ピンを別番号で呼んでいるだけ＝機能等価。表示灯/R-RYと
# 同型で device-level=(ns,term)ネットの上位集合＝hit単調非減少＝母体(node_primary)不変＝回帰ゼロ(加点のみ)。
# 増分hitは手本で真の機能一致か抜取り確認済(◎誤答ゼロ)。False で従来の端子一致に戻せる(A/B用)。
_SEL_DEVLEVEL = True
# 補助リレー(RU4S/RU2S=AXR: 86X/52X 等)の接点端子を機器単位で畳む。接点ピンは図面に極割付もCOM↔NO向き(9/5)も
# 符号化されず、標準番号(NO5-8/COM9-12/NC1-4/coil13-14)は分かっても『どの描かれた接点が何極か』が幾何で一意に
# 決まらない(0bc-143: 同一単極が9/5と5/9の両並び)→個別付番は◎誤答。茂泉様承認(2026-12-15 共同読み: 手本と同じに
# なるなら機器単位でよい)。選択SW(_SEL)・表示灯(_LAMP)と同型で device-level=加点のみ=母体不変=回帰ゼロ構造的。
# 増分hitは手本で1本ずつ本物(リレーが実ネットを共有)か検証(◎誤答ゼロ)。まず86X/52Xから(他AXRは検証後に拡張)。
_AXR_DEVLEVEL = True
# タイマ(2T/2A/2B=TM)の接点を機器単位で畳む。手本は各タイマ1接点のみ使用(瞬時/限時の別配線なし)で
# 機能的◎誤答なしを裏取り済(0bc-171)。茂泉様承認。device-level=加点のみ=母体不変=回帰ゼロ構造的。素の'2'は21/27と衝突で除外。
_TMR_DEVLEVEL = True
# 接地TB端子の回路(端子'401E'→401)を present/hit 候補に加える(接地 回路E→BOX の採点取りこぼし解消)。A/B用・既定ON。
_TB_EARTH_TERMCIRC = True
# 主回路の引込/母線給電 TB-<台>:<g>R→MCCB:1 で、本番TB端点に相手(遮断器)回路ノードを追加(端子'1R'に
# 回路が無く総称畳みされる分を手本TB(相手回路畳み)と一致させる)。加点のみ。A/B用・既定ON。
_MC_TB_OTHERCIRC = True
_tb_ctx_cache = {}

# デバッグ: score_production_net の欠落(present欠落/netgap)を収集する(診断用・既定OFF)。
_COLLECT_GAPS = False
_LAST_GAPS = []

# 【2026-12 集合表示灯F<<透過】茂泉様裏取り: 5-12043のF<<=扉面の集合表示灯(KHE)等を色別に束ねる
# 操作回路の中継端子台。手本は『機器 ↔ F<<:<色>-<n>』と中継名で記すが、同じ色端子は1つの電気
# ノード=そこに繋がる機器は本来すべて同一ネット。本番はDXFから生成するためF<<を知らず present-miss。
# 採点で F<< を透過する: 辺『X ↔ F<<:c』を、F<<:c に繋がる他機器(手本参照=色はそのまま踏襲)が
# build で X と同一ネットかで判定(＝F<<の束ねを本番が再現できているか)。本番ハーネス出力は不変。
# 既定ON(茂泉様確定2026-12-18)。F<<を持つ製番は現状5-12043のみ=他製番は _fxx_map が空=
# ep_netsのF<<分岐に到達しない=不変=回帰ゼロ(構造的)。FXX_TRANSPARENT=0 で明示OFF(A/B用)。
_FXX_TRANSPARENT = os.environ.get('FXX_TRANSPARENT', '1') not in ('0', '')
# 【2026-12-22 茂泉様・端子台表(A6=設計指示)連携】端子台表PDFから『号線→TB台番号』を得て、
# 生成ネット(号線)に設計確定のTB台ノード('TBS:<台>')を付与する。手本のTB-N端点も node_cands で
# ('TBS:<台>') に畳むため、集合ハブ(TB-63/64等=扉信号/盤渡り/監視の収束点・DXF非実在)への
# 機器接続が設計データから◎で一致する(手本を見ずに端子台表から確定)。端子台表の無い製番・
# 号線が載らない行は不変=回帰ゼロ。TANSHI_BUS=1 で有効(既定OFF・全16A/Bで回帰ゼロ実証後に判断)。
_TANSHI_BUS = os.environ.get('TANSHI_BUS', '0') not in ('0', '')

# 【2026-12 TB中継/集約端子台 透過】TB63/64/13/23/中継3 等=配置図(内部配置図)のみに在る操作回路の
# 中継/集約端子台。手本は『機器 ↔ TBn』と中継名で記すが、本番はトレースで繋げない(操作回路図に
# 描かれない物理端子台)。既存のTB畳み(('TB',回路))で救えなかったTB端点だけ、同じTBノードに手本で
# 繋がる仲間機器(=本来1電気ノード)が build で相手と同一ネットかで透過判定(F<<透過と同型)。既存の
# TB畳み命中は保持(res非空なら透過しない)=純加点。本番ハーネス出力は不変。既定OFF(TBは全製番に在る
# =回帰は全製番A/Bで実測してから既定ONを判断)。TB_RELAY_TRANSPARENT=1 で有効。
_TB_RELAY_TRANS = os.environ.get('TB_RELAY_TRANSPARENT', '0') not in ('0', '')
# 手本の裸ロケーター文字(例 'C')を『そのシート(=盤)の盤番号』で実機器へ解決する(茂泉様確定2026-12-21)。
# 手本のハーネス表は1枚=1盤で盤番号が自明なため文字は裸(盤跨ぎでは多義)。グローバルな文字確定
# (letter_map)でなく、各シートの盤番号(fi)の割付(letmap[文字][盤])を最優先に使う。DCT製番は手本が
# 盤接頭付き(1-C)で裸文字に当たらないため不変=回帰ゼロ。LOCATOR_RENAME思想(実機器名で扱う)の照合側。
_SHEET_LETTER = os.environ.get('SHEET_LETTER', '1') not in ('0', '')
# 役割別集合母線(SC/RC/LT/BZ)の統合は harness_sheet.build_sheet 側で号線統合として実施
# (本番produce出力にも反映・茂泉様確定2026-12-20)。採点は統合後のmembersで1ネット照合する。

# 機能等価ブリッジ救済(制御リレー接点の極番号非依存照合)。【既定ON=茂泉様確定2026-12-13】
# 公式②は「機能的一致」で測る(極番号違い等の機能等価を一致と数える)。netgap のうち「本番が
# 手本の指す相手を実際に橋渡ししている(過剰一致ゼロ=◎誤答ゼロ)」ものだけ機能hitへ救済(追加のみ=
# recall単調非減少=回帰ゼロ・採点のみに作用し本番ハーネス出力は不変)。func_bridge 参照(0bc-148)。
_FUNC_BRIDGE = True


def _partsub(ns, pfull, dev2nets, default):
    """手本の人呼称(略称)を、PARTS(canon)の部分文字列として一意に含む生成済み機器へ解決する。
    例 手本 'ﾀｲﾏﾕﾆｯﾄ' → PARTS '年間ﾌﾟﾛｸﾞﾗﾑﾀｲﾏﾕﾆｯﾄ' を持つ機器 YTM。len≥4・一意・生成済みのときだけ。
    _dev_resolve の同ルールを主経路用に切り出したもの(他の曖昧ルールは退行源のため使わない=0bc-93)。"""
    tk = dn.canon(dn.strip_marks(str(ns)).upper())
    if len(tk) < 4:
        return default
    hits = {dv for cp, dv in pfull if tk in cp}
    if len(hits) == 1:
        c = next(iter(hits))
        if c in dev2nets:
            return c
    return default


def _spec_bases(s):
    """TB形式文字列から基本形式トークン集合(BN75W 等)。スケルトンとD002の突合に使う。"""
    return set(re.findall(r'BN[H]?\d+[LMW]+', str(s or '')))


def _tb_strip_ctx(seiban_dir):
    """内部配置図Dから (lays, byface, circ2tb)。
      byface  : {回路群(1桁): [(台番号, pos)]}  ストリップ群。
      circ2tb : {回路(3桁): 台番号}  茂泉様指摘=「その回路のMCCBが繋がるTB」。回路のMCCB/ELCBの位置に、
                同じ面内で最も近いストリップを割当てる。さらに茂泉様指摘=スケルトンのTB形式(BN75W等)で
                候補を絞ってから選ぶ(面内に同形式が複数ある時のみ幾何で決める)＝102/103等の取り違えを解消。
    Layout は製番ごとにキャッシュ。"""
    import math
    if seiban_dir in _tb_ctx_cache:
        return _tb_ctx_cache[seiban_dir]
    from .layout import Layout
    from . import harness_produce as HP
    lays = []
    for p in (glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.dxf')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.DXF'))):
        try:
            L = Layout(p)
            if getattr(L, 'devices', None):
                lays.append(L)
        except Exception:
            pass
    byface = collections.defaultdict(list)
    try:
        for tb, pos in HP._tb_blocks(lays).items():
            m = re.match(r'(\d)', str(tb))
            if m:
                byface[m.group(1)].append((str(tb), pos))
    except Exception:
        pass
    # スケルトン(E図面)のTB形式: 回路 → {形式} / D002のTB形式: 台番号 → {形式}
    circ_spec = collections.defaultdict(set)
    tbspec = {}
    for p in (glob.glob(os.path.join(seiban_dir, '図面データ_*E0*.dxf')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*E0*.DXF'))):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {k.dxf.tag: (k.dxf.text or '').strip() for k in ins.attribs}
            if a.get('DEVICE', '').upper() in ('TB', 'TB1', 'TB2') and \
               re.fullmatch(r'\d{3}', a.get('DEVICE1', '')) and a.get('TYPE'):
                circ_spec[a['DEVICE1']].update(_spec_bases(a['TYPE']))
    for p in (glob.glob(os.path.join(seiban_dir, '図面データ_*D002.dxf')) +
              glob.glob(os.path.join(seiban_dir, '図面データ_*D002.DXF'))):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            a = {k.dxf.tag: (k.dxf.text or '').strip() for k in ins.attribs}
            mm = re.fullmatch(r'TB(\d+)', a.get('DEVICE', '').upper())
            if mm and a.get('TYPE_SPEC'):
                tbspec[mm.group(1)] = _spec_bases(a['TYPE_SPEC'])
    # 回路のMCCB/ELCB位置 → 面内(＋スケルトン形式一致)で最も近いストリップ台番号
    circ2tb = {}
    brk = {}
    for L in lays:
        for k, pos in getattr(L, 'devices', {}).items():
            mm = re.match(r'(MCCB|ELCB|NFB|ELB)-?(\d{3})', str(k).upper())
            if mm:
                brk.setdefault(mm.group(2), pos)
    for c, pos in brk.items():
        cand = byface.get(c[0], [])
        want = circ_spec.get(c, set())
        if want:
            filt = [t for t in cand if tbspec.get(t[0], set()) & want]
            if filt:
                cand = filt              # 形式が一致するストリップに限定(同形式が複数なら幾何で決める)
        if cand:
            circ2tb[c] = min(cand, key=lambda t: math.hypot(t[1][0] - pos[0], t[1][1] - pos[1]))[0]
    ctx = (lays, byface, circ2tb)
    _tb_ctx_cache[seiban_dir] = ctx
    return ctx


def _circ_group(sym):
    m = re.search(r'(\d)\d{2}', re.sub(r'[-\s]', '', str(sym)))
    return m.group(0)[0] if m else ''


def _tb_dai(seiban_dir, members):
    """この号線(net)のTBに付く設計台番号の候補集合を引く。◎誤答ゼロ: 推測で桁を作らず設計レイアウトから。
    加点専用の採点なので、2つの手がかりを両方候補にする(どちらかが手本と合えば一致＝退行なし):
      (1) 回路のMCCBが繋がるTB(circ2tb・茂泉様指摘)＝ネットの回路→その回路のTB台番号。
      (2) 回路群(面)内で内部機器に最も近いストリップ。
    どちらも引けなければ空集合(→従来の回路畳み込みのみ)。"""
    import math
    lays, byface, circ2tb = _tb_strip_ctx(seiban_dir)
    out = set()
    if not byface:
        return out
    for m in members:
        dev = (m.get('device') or ''); no = (m.get('no') or '')
        if dev.upper() == 'TB':
            continue
        # (1) 回路のMCCBが繋がるTB
        c = _circ_num(f'{dev}-{no}' if no else dev)
        if c and c in circ2tb:
            out.add(circ2tb[c])
        # (2) 回路群内で機器位置に最も近いストリップ
        g = _circ_group(no or dev)
        if g and byface.get(g):
            pos = None
            for L in lays:
                try:
                    pos = L.device_pos(f'{dev}-{no}' if no else dev) or L.device_pos(dev)
                    if pos:
                        break
                except Exception:
                    pass
            if pos:
                out.add(min(byface[g], key=lambda t: math.hypot(t[1][0] - pos[0], t[1][1] - pos[1]))[0])
    return out


def _produce_nets(seiban_dir, add_main_circuit=False, tu_role_of=None):
    """本番生成器のネット(号線)を正規化ノード集合のリストで返す。
    戻り (nets, node2net, prod_syms)。TB→(TB,回路)・接点→NO/NC。配線図が無い等で不可なら空。
    採点は本番の『生成した結線』を測るので、不備ゲート(produce)でなく生成の核 `harness_sheet.build_sheet`
    を直接使う(不備で sheet=None になって測れない製番=3-14022 等を回避。不備は主回路母線の確認で
    ハーネス制御の生成品質とは独立)。

    add_main_circuit=True: 主回路ハーネス線(LUG→遮断器→TB・接地)を main_circuit.generate で起こして
      ネットに追加する。単線図は3相を1本で描くためトレーサ(build_sheet)は相別配線を出せないが、
      手本(≤5.5sq)には入る＝境界を手本に合わせた今、本番も生成すべき分。既定Falseで従来不変。"""
    from . import harness_sheet as HS
    seq = _seq_paths(seiban_dir)
    if not seq:
        return [], {}, set(), {}
    skel = _skel_paths(seiban_dir)
    # 【2026-12 主回路draws削除バグ修正】main_circuit.generate は『完成化後』の seq/skel を
    # 参照していたが、完成化の一時ディレクトリは下の finally で rmtree 済み→削除済みパスを読む→
    # 完成化対象だった主回路図(電動機の 51/52 等)が読めず、モータフィーダ 51→TB が mcw から
    # 丸ごと欠落していた(実測 1-12188-133: 51301-304→TB が未命中=xnets空)。main_circuit は
    # DEVICE ブロックを読むだけで完成化(ブランク端子補完)は不要なので、『完成化前の元パス』で
    # 生成する。元ファイルは削除されないので安全。回帰は全製番A/Bで実測。
    _seq_orig, _skel_orig = list(seq), list(skel)
    _MC_ORIG = os.environ.get('MC_ORIG_PATHS', '1') not in ('0', '')  # A/B用トグル(既定=修正ON)
    # 2人目: トレース前に図面を完成化(リレーコイル等の型式端子補完)。端子が増えた図面のみ一時完成版に
    # 差し替え(ブランク端子の無い盤は元ファイル=不変=回帰ゼロ)。0bc-144/146。
    import shutil as _sh
    from . import complete_terminals as _ct
    seq, _tmp1 = _ct.complete_for_trace(seq)
    skel, _tmp2 = _ct.complete_for_trace(skel)
    try:
        sheet = HS.build_sheet(seq, skel_paths=skel,
                               seiban=os.path.basename(seiban_dir.rstrip('/')).split('_')[0])
    except Exception:
        return [], {}, set(), {}
    finally:
        for _t in (_tmp1, _tmp2):
            if _t:
                _sh.rmtree(_t, ignore_errors=True)

    def msym(m):
        dev = (m.get('device') or '').strip(); no = (m.get('no') or '').strip()
        return f'{dev}-{no}' if (no and not re.fullmatch(r'[A-Za-z]+', no)) else dev
    # 盤間渡り: 号線(等電位ネット)の機器が2盤以上に跨れば渡りコネクタ R-F(P)/L-F(R) で繋がる
    # (本番 connector_crossover と同義)。盤帰属は内部配置図の板金箱(panel_assign)で確定。
    # 渡りをbuildにも生成して truth(R-F/L-F機器)と照合する(茂泉様確定)。
    _dpanel = {}
    if _SCORE_WATARI:
        try:
            from . import panel_assign as _pa
            _dpanel = _pa.device_panel(seiban_dir)
        except Exception:
            _dpanel = {}
    _RF_P = (_nsym('R-F(P)', {}), '')
    _LF_R = (_nsym('L-F(R)', {}), '')
    nets = []
    node2net = collections.defaultdict(set)
    dev2nets = collections.defaultdict(set)      # 機器sym → 出現ネット(端子によらず)。空欄端子の表示灯/押ボタン照合用。
    dev52_auxno = collections.defaultdict(set)   # 接触器52sym → aux-NO接点で出現するネット(aux-NO同士の機能等価畳み用)。
    dev52_auxnc = collections.defaultdict(set)   # 接触器52sym → aux-NC接点で出現するネット(aux-NC同士)。主極/コイル/?は非対象。
    tu_role_nets = collections.defaultdict(set)  # (伝送ユニットsym, 役割P/S/C) → 出現ネット(電源/伝送信号を役割で畳む)。
    prod_syms = set()
    for row in (sheet or []):
        circs = set()
        members = []
        for m in row.get('members', []):
            s = _nsym(msym(m), {})
            prod_syms.add(s)
            members.append((s, m.get('terminal') or ''))
            c = _circ_num(msym(m))
            if c and not s.upper().startswith('TB'):
                circs.add(c)
        dais = _tb_dai(seiban_dir, row.get('members', [])) if _TB_STRIP else set()
        ns = set()
        for (s, t) in members:
            if s.upper().startswith('TB'):
                # 従来の回路畳み込みは残しつつ(母体不変)、設計台番号ノードを"追加"する(加点のみ・退行なし)。
                for c in (circs or {''}):
                    ns.add(('TB', c))
                for dai in dais:
                    ns.add(('TBS:' + dai, ''))        # 設計台番号候補(MCCB基準＋面内最寄り)
                # 端子台表(設計A6)で号線に付いたTB台(build_sheet _apply_tanshi_tbが付番)も候補に。
                # 手本のTB-N端点も node_cands で ('TBS:<台>') に畳むため集合ハブTB-63/64等が一致。
                _mm = re.match(r'TB-?(.+)$', s)
                if _mm and not _mm.group(1).startswith('仮'):
                    ns.add(('TBS:' + _mm.group(1), ''))
            else:
                ns.add((s, _fold_term(s, t)))
        if _SCORE_WATARI and _dpanel and len(ns) >= 2:
            # 渡りコネクタ R-F(P)/L-F(R) の追加条件(茂泉様確定2026-12):
            #   ① 盤間配線がある かつ ② 設計の端子台(TB)を経由しない配線である。
            # コネクタは設計図に無く製造で追加・端子番号も製造任意(手本と異なって可=ピン畳み)。
            # TB経由の盤間配線は『渡り用TB』の担当でコネクタではない。
            _watari = False
            if _WATARI_EDGE:
                # 【edge-level(既定)】当該"電線"の両端が別盤かつ両端とも非TBなら盤間直接配線=コネクタ。
                # 機器→TB→機器(各電線がTB端を持つ)はTB経由=非コネクタ。号線ネットに別分岐のTBが居ても
                # 当該電線がTBを介さなければ発火する(ネット単位の粗い除外=偽陰性を解消)。
                for w in (row.get('wires') or []):
                    pe = w.get('from') or {}
                    qe = w.get('to') or {}
                    mp = msym(pe)
                    mq = msym(qe)
                    if mp.upper().startswith('TB') or mq.upper().startswith('TB'):
                        continue              # TB経由の電線=コネクタでない
                    pp = _dpanel.get(_nsym(mp, {})) or _dpanel.get(mp)
                    pq = _dpanel.get(_nsym(mq, {})) or _dpanel.get(mq)
                    if pp and pq and str(pp) != str(pq):
                        _watari = True        # 非TB↔非TB の盤間直接電線=コネクタ
                        break
            else:
                # 【net-level(A/B用)】号線ネットの非TB機器が2盤跨ぎ。_WATARI_TB_GATE でTBメンバー排除。
                _pans = set()
                _has_tb = False
                for (s, t) in members:
                    if s.upper().startswith('TB'):
                        _has_tb = True
                        continue
                    p = _dpanel.get(s) or _dpanel.get(_nsym(s, {}))
                    if p:
                        _pans.add(str(p))
                _watari = (len(_pans) >= 2 and not (_WATARI_TB_GATE and _has_tb))
            if _watari:
                ns.add(_RF_P)
                ns.add(_LF_R)
                if _WATARI_PANEL:
                    # 盤付き(追加): ネット内の非TB機器の盤ごとに ('WATARI',<盤>) を付ける。
                    # generic _RF_P/_LF_R は残す(他コードの dev2nets 参照の副作用回避)。
                    for (s, t) in members:
                        if s.upper().startswith('TB'):
                            continue
                        p = _dpanel.get(s) or _dpanel.get(_nsym(s, {}))
                        if p:
                            ns.add(('WATARI', str(p)))
            if (_WATARI_PANEL and _AMP_AUG and not _watari
                    and any(_is_watari_conn(n[0]) for n in ns)
                    and any('増幅器' in str(n[0]) or str(n[0]).upper().startswith('AMP') for n in ns)):
                # 増幅器(箱3)の信号ネット(増幅器:入力/出力→L-F(R))を盤付き照合へ昇格。増幅器は盤内で
                # 盤span未検出だがL-F(R)で箱2へ渡る=渡り扱い: 盤付き ('WATARI',<盤>) + 総称 ('WATARI','')。
                # 【限定】増幅器を含むネットのみ(汎用の明示コネクタ昇格は 5-26012 の中欠用/LUG ネット構造を
                # 乱し hit→netgap の回帰を起こすため・A/B実測2026-12)。他の明示コネクタ(LUG/中欠用)は別途。
                for (s, t) in members:
                    if s.upper().startswith('TB'):
                        continue
                    p = _dpanel.get(s) or _dpanel.get(_nsym(s, {}))
                    if p:
                        ns.add(('WATARI', str(p)))
                ns.add(('WATARI', ''))
        if ns:
            idx = len(nets)
            nets.append(ns)
            for n in ns:
                node2net[n].add(idx)
            for (s, t) in members:
                if not s.upper().startswith('TB'):
                    _dsym = _nsym(s, {})
                    dev2nets[_dsym].add(idx)
                    if _CONT52.match(_dsym):
                        _k = _cp.function(str(t), _dsym)
                        if _k == 'NO':
                            dev52_auxno[_dsym].add(idx)
                        elif _k == 'NC':
                            dev52_auxnc[_dsym].add(idx)
                    if _TU_ROLE_FOLD and _TU_DEV.match(_dsym):
                        _tr = (tu_role_of(_dsym, t) if tu_role_of else _tu_role(t))
                        if _tr:
                            tu_role_nets[(_dsym, _tr)].add(idx)

    if add_main_circuit:
        # 主回路ハーネス線(LUG→遮断器→TB・接地)を生成してネット追加(トレーサが出せない相別配線)。
        try:
            from . import main_circuit as _mc
            # skel/D0*(受変電・制御盤の主回路図)に加え、seq(展開接続図 H00x)も渡す。
            # 分電盤は主回路・遠方監視とも H00x にあり、skel/D0* が無い(seqのみ)ため。
            # 監視結線は X_RY_NO 符号を持つ盤のみ生成＝他盤は不変(回帰は実測で確認)。
            _mc_skel, _mc_seq = (_skel_orig, _seq_orig) if _MC_ORIG else (skel, seq)
            draws = sorted(set(_mc_skel) | set(_mc_seq) |
                           set(glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.DXF'))) |
                           set(glob.glob(os.path.join(seiban_dir, '図面データ_*D0*.dxf'))))
            mcw = _mc.generate(draws, seiban=os.path.basename(seiban_dir.rstrip('/')).split('_')[0])
        except Exception:
            mcw = []

        def _ep_circ(endpoint):
            sym, term = (str(endpoint).split(':', 1) + [''])[:2]
            if _nsym(sym, {}).upper().startswith('TB'):
                return ''
            return _circ_num(sym) or _grp_circ(sym) or _circ_num(term)

        def _mc_nodes(endpoint, other_circ=''):
            sym, term = (str(endpoint).split(':', 1) + [''])[:2]
            s = _nsym(sym, {})
            if s.upper().startswith('TB'):
                base = _circ_num(term) or _circ_num(sym)
                if not base and other_circ and str(other_circ).startswith('G'):
                    # 発電機群給電の中継TB: 系(<系>G)でキー化し総称('TB','')を出さない。
                    # 総称を出すと系をまたぐ中継TBが ('TB','') で誤併合する(name_agnostic退行)。
                    out = {('TB', other_circ)}
                    m = re.match(r'TB-?(.+)$', s, re.I)
                    dai = m.group(1) if m else ''
                    if dai and not re.match(r'^仮', dai):
                        out.add(('TBS:' + dai, ''))
                    return out, None
                out = {('TB', base)}
                if _MC_TB_OTHERCIRC and other_circ:
                    # 相手端点の回路(給電先 遮断器等)ノードを追加。引込/母線給電 TB-<台>:<g>R→MCCB:1 では
                    # TB端子('1R')に回路が無く本番は総称('TB','')へ畳むが、採点は手本TBを相手回路で畳む
                    # (('TB','101'))ため不一致。相手回路ノードを足して一致させる(加点のみ=退行ゼロ)。
                    out.add(('TB', other_circ))
                m = re.match(r'TB-?(.+)$', s, re.I)
                dai = m.group(1) if m else ''
                if dai and not re.match(r'^仮', dai):
                    out.add(('TBS:' + dai, ''))
                return out, None
            return {(s, _fold_term(s, term))}, s
        for w in mcw:
            fc = _ep_circ(w.get('from', '')); tc = _ep_circ(w.get('to', ''))
            na_, da = _mc_nodes(w.get('from', ''), other_circ=tc)
            nb_, db = _mc_nodes(w.get('to', ''), other_circ=fc)
            ns = set(na_) | set(nb_)
            if not ns:
                continue
            idx = len(nets)
            nets.append(ns)
            for n in ns:
                node2net[n].add(idx)
            for dd in (da, db):
                if dd:
                    prod_syms.add(dd)
                    dev2nets[dd].add(idx)
    return nets, node2net, prod_syms, dev2nets, dev52_auxno, dev52_auxnc, tu_role_nets


_BT_ORDER = ['MCCB', 'ELCB', 'NFB', 'ELB', 'ACB', 'LBS', 'WHM', 'FMM', 'CT', 'PT', 'ZCT',
             'SPDET', 'SPD', 'ﾏﾙﾁ', 'FWL', 'FAL', 'OLAL', 'OLEL', 'WL', 'GL', 'RL', 'YL', 'OL',
             'BZX', 'BZ', '52Y', '52X', '86X', '30Y', '30X', 'AUXRY', 'RRYR', 'RRY', 'RTR',
             'TLR', 'CX', 'FX', 'SX', 'ALX', 'ELX', 'SPX', 'CP', 'PL', 'TB', 'ETT', 'ET', 'BOX']


def _base_type(sym):
    """名前除き採点の型(対応付け制約)。遮断器はMCCB/ELCB別、計器/ヒューズ/リレー/ランプ等は記号先頭。
    同型のみ対応付け可(別型を取り違えて偽合格させない)。"""
    s = re.sub(r'[-\s]', '', str(sym).upper())
    for t in _BT_ORDER:
        if s.startswith(re.sub(r'[-\s]', '', t.upper())):
            return t
    m = re.match(r'([A-Z]+|[^\x00-\x7f]+)', s)
    return m.group(1) if m else s


def _is_lug(sym):
    """圧着端子(LUG)か。茂泉様確定(2026-11): LUGは余計な情報＝採点対象外。
    手本の素'LUG'・'LUG-1'..'LUG-6'(表記ゆれ 'LUG3' 'LUG-3')を対象にする。
    計量端子台 'LUG-TB<n>' 等(TB付き)は対象外にしない。"""
    s = re.sub(r'\s', '', str(sym).upper())
    return bool(re.fullmatch(r'LUG-?\d*', s))


_SPD_SEP_RE = re.compile(r'^SPD[・\-]?分離器(\d+)$')


def _spd_sep_alias(na, dev2nets):
    """手本 'SPD分離器N'(DEVICE=SPD/NO=分離器N) → 生成 'SPDN'(同一のSPD分離器)。
    別名化は『SPD分離器N が生成側に無く、SPDN が在る』時だけ(◎誤答ゼロ・退行ゼロ)。
    一部の盤は生成側が配置図由来で既に 'SPD分離器N' を持ち命中している→その時は触らない
    (無条件付替えは SPDN の別ネットへ移して命中を壊す=4-29033で実測-3命中・0bc)。"""
    if str(na) in dev2nets:
        return na
    m = _SPD_SEP_RE.match(str(na))
    if m:
        cand = 'SPD' + m.group(1)
        if cand in dev2nets:
            return cand
    return na


def score_production_net(seiban_dir, dev_level=False, add_main_circuit=True, name_agnostic=False):
    """【本番採点＝②実生成一致】本番 produce() 出力をネット単位で採点。場外ケーブル(R-F/L-F)は対象外。
    素ロケーター文字は相手端点の盤(無ければファイルの盤)で一意の実機器へ解決。
    戻り: {seiban,truth,present,hit,recall,present_rate}。present=両端が本番出力に在る辺数(カバレッジ寄り指標)。

    dev_level=False(既定・公式②＝退行ゼロ): ノード＝(実機器, 端子機能)。端子番号も一致を要する。
    dev_level=True(診断・『端子番号は入力済み』前提の上限): 非TB端点を機器単位で照合する
      (端子番号は現場で人が入力する前提＝採点では所与とみなす)。TB台番号/接点機能は従来どおり。
      公式②との差＝端子番号当ての損失(人手入力で解消)。残差＝カバレッジ＋ネット構成の実課題。"""
    lmap = locator_resolution(seiban_dir)
    _pa = _parts_alias(seiban_dir)         # PARTS(人の呼称)→機器名 1:1別名(手本 '伝送ﾕﾆｯﾄ'↔本番 'CPU' 等)
    _pa.update(_main_breaker_alias(seiban_dir))   # 主幹 ELCB-1↔MCCB-1(同一の漏電付主幹)
    # 伝送ユニットの端子→役割マップ(茂泉様方針2026-12-25: 型式から端子を把握し電源/伝送を理解)。
    # terminal_cache(is_tu_unit)の登録端子を役割(P電源/S伝送信号/C伝送線)へ、機器の型式(DXF)経由で引く。
    # これで手本の数値端子(EEU:4/2=電源, R-TR:1/2=2次=電源)も役割判定でき、名前違いを役割で畳める。
    _TU_ROLE_OF = _build_tu_role_of(seiban_dir) if _TU_ROLE_FOLD else (lambda d, t: _tu_role(t))
    nets, node2net, prod_syms, dev2nets, dev52_auxno, dev52_auxnc, tu_role_nets = _produce_nets(
        seiban_dir, add_main_circuit=add_main_circuit, tu_role_of=_TU_ROLE_OF)
    _pfull = [(cp, dv) for (cp, dv) in _parts_full(seiban_dir) if dv in dev2nets]  # 部分一致別名(略称)用・生成済のみ
    # 盤付き渡り照合用: 機器→盤(内部配置図の板金箱)。手本の渡り辺の相手機器から盤を引いて照合する。
    _dpanel_sc = {}
    if _WATARI_PANEL:
        try:
            from . import panel_assign as _pa_sc
            _dpanel_sc = _pa_sc.device_panel(seiban_dir)
        except Exception:
            _dpanel_sc = {}

    def _watari_panel_nets(other_dev):
        """渡りコネクタ端点を、相手機器の盤で解決してシステムの渡りネット(idx集合)を引く。
        盤不明の機器は ('WATARI','') 総称fallbackで従来どおり畳む(回帰ゼロ)。"""
        p = str(_dpanel_sc.get(other_dev) or _dpanel_sc.get(_nsym(other_dev, {})) or '')
        if p:
            return set(node2net.get(('WATARI', p), set()))   # 盤既知=その盤の渡りネットのみ(絞る)
        return set(node2net.get(('WATARI', ''), set()))      # 盤不明=総称(全渡りネット・従来畳み)

    # 中継端子台透過(F<<=集合表示灯裏端子/TB=中継・集約端子台)。手本の中継ノードに繋がる機器集合。
    # 同じ中継ノード=1電気ノードなので、そこに繋がる機器は本来すべて同一ネット。色/台番号は手本踏襲。
    _fxx_map = collections.defaultdict(set)          # F<<:<色端子> -> {(機器,端子)}
    _tb_relay_map = collections.defaultdict(set)     # (TB台, 端子) -> {(機器,端子)}
    if _FXX_TRANSPARENT or _TB_RELAY_TRANS:
        for _e in truth_edges(seiban_dir, lmap):
            _el = list(_e)
            for _i, (_s, _t) in enumerate(_el):
                _ss = str(_s)
                _is_fxx = (_ss == 'F<<')
                _is_tb = _ss.upper().startswith('TB')
                if (_is_fxx and _FXX_TRANSPARENT) or (_is_tb and _TB_RELAY_TRANS):
                    for _j, (_os, _ot) in enumerate(_el):
                        if _j == _i:
                            continue
                        _mate = (_nsym(str(_os), _pa), _ot)
                        if _is_fxx:
                            _fxx_map[_t].add(_mate)
                        else:
                            _tb_relay_map[(_nsym(_ss, _pa), _t)].add(_mate)

    # 機能等価ブリッジ救済(既定OFF)。制御リレー接点の極番号任意化を機能一致として救済。
    _fb_pairs = set()
    if _FUNC_BRIDGE:
        try:
            from . import func_bridge as _fbm
            _fb_pairs = _fbm.rescue_for(seiban_dir)
        except Exception:
            _fb_pairs = set()

    def _fb_hit(na_, nb_):
        if not _fb_pairs:
            return False
        import re as _re2
        x = _re2.sub(r'[-\s]', '', str(na_)).upper()
        y = _re2.sub(r'[-\s]', '', str(nb_)).upper()
        return (x, y) in _fb_pairs

    def _dev_resolve(ns):
        """手本の機器トークンを本番 dev2nets のキーへ。exact(_pa)→不一致なら部分一致(略称)フォールバック。
        略称: トークン(canon,≥4字)が あるPARTS(canon)の部分文字列で、該当機器が唯一かつ生成済のときのみ採用。"""
        k = _nsym(ns, _pa)
        if k in dev2nets:
            return k
        tk = dn.canon(dn.strip_marks(str(ns)).upper())
        # SPD接地バーの別名: 手本は素'SPD'と書くが、システムは「ETバーと分かる」'SPD-ET'に統一(茂泉様方針)。
        # 手本の素'SPD'(ETバー)を 本番'SPD-ET' と同一視する(本番に'SPD-ET'が在るときのみ=安全)。
        if tk == 'SPD':
            cand = _nsym('SPD-ET', _pa)
            if cand in dev2nets:
                return cand
        if len(tk) >= 4:
            hits = {dv for cp, dv in _pfull if tk in cp}
            if len(hits) == 1:
                return next(iter(hits))
        # 番号保存の部分一致: 手本 'PARTS基+<n>'(例 增幅器-1→'増幅器1') を 図面 DEVICE '<X><n>'(同番号)へ。
        # PARTSが複数機器に跨り1:1別名が作れない時(增幅器→AMP1/AMP2)、基の部分一致＋末尾番号一致で一意に解く。
        mnum = re.match(r'^(.*?)(\d+)$', tk)
        if mnum and len(mnum.group(1)) >= 3:
            base, num = mnum.group(1), mnum.group(2)
            hits = {dv for cp, dv in _pfull if base in cp and dv.endswith(num)}
            if len(hits) == 1:
                return next(iter(hits))
        # 結合遮断器名(手本 'MCCB-101-103'=複数遮断器の警報まとめ)→個別の先頭が本番に在れば採用。
        # DCT製番の警報回路で、範囲表記の遮断器を個別機器へ寄せる(出現率/被覆向上・◎誤答ゼロ=本番在のみ)。
        mcomb = re.match(r'^(MCCB|ELCB|NFB|ELB)(\d{3}|\d[A-Z]\d)(?:\.?(?:\d{3}|\d[A-Z]\d))+$', tk)
        if mcomb:
            cand = _nsym(f'{mcomb.group(1)}-{mcomb.group(2)}', _pa)
            if cand in dev2nets:
                return cand
        # SPD分離器の別名(手本 'SPD-分離器1' ↔ 本番 'SPD-1')。
        msp = re.search(r'SPD.*?分離器\s*(\d+)', str(ns))
        if msp:
            cand = _nsym(f'SPD-{msp.group(1)}', _pa)
            if cand in dev2nets:
                return cand
        # ONボタン(手本 'ON-<n>')↔入ボタン(本番 '入<n>')。同一の操作押ボタンの英/和別名。
        # 本番は押ボタンブロックの CMNTJ1='入' から '入<n>' を生成する(0bc-51)ため、手本が 'ON' と
        # 書いた同一ボタンは '入<n>' に解決する(本番に在るときのみ=安全・◎誤答ゼロ)。
        mon = re.fullmatch(r'ON-?(\d+)', str(ns).strip(), re.I)
        if mon:
            cand = _nsym(f'入-{mon.group(1)}', _pa)
            if cand in dev2nets:
                return cand
        return k
    dev_panel = _dev_panel_map(seiban_dir)
    letmap = _letter_panel_map(seiban_dir, dev_panel)
    _letmap_is_assign = False                 # letmapがDCT由来(_letter_panel_map)か位置採番(_letter_assign_map)か
    if not letmap:
        # DCT(機器相番号)が無い製番は内部配置図D001の位置ベース採番で素letterを解決する。
        letmap = _letter_assign_map(seiban_dir)
        _letmap_is_assign = True              # DCT無し=裸文字のシート盤番号解決を許可(DCT有りは従来確定を維持)
    basemap = _letter_base_map(seiban_dir)   # 基明記locator('1I'等)の曖昧なし解決用(推測ゼロ)

    from . import fromto_coverage as _fc

    def is_ext(sym, term=''):
        # 盤間渡りコネクタ R-F(P)/L-F(R) は『それぞれの盤の機器』として採点に含める(茂泉様確定)。
        # 端子=任意ピンは _fold_term が畳む。太物(≥8sq)場外は is_oversize で別途除外。
        if _SCORE_WATARI and _is_watari_conn(sym):
            return False
        # それ以外の場外ケーブル(電線色-番号端子等)はハーネス範囲外として従来どおり除外。
        return _fc._is_external_key((str(sym), str(term)))

    def is_oversize(w):
        # 境界＝手本に合わせる(茂泉様確定2026-11)。主回路(1人目)とハーネス(3人目)の境は
        # 太物(≥8sq=別工程・別ファイル⑤⑥)で、手本(④)には≤5.5sqのみが入る＝手本が境界の正。
        # ∴機器種別(旧is_main)で切らず、電線サイズ≥8sqだけを範囲外にする(手本にある配線は全てハーネス対象)。
        m = re.match(r'([\d.]+)', str(w.get('size') or ''))
        return bool(m) and float(m.group(1)) >= 8.0

    def node_primary(ns, term, other_ns):
        # 母体(tot)判定用の正準ノード＝従来の回路畳み込み(母体を変えない＝退行ゼロ)。
        if ns.upper().startswith('TB'):
            return ('TB', _circ_num(other_ns) or _grp_circ(other_ns) or _circ_num(ns))
        return (ns, _fold_term(ns, term))

    def node_cands(ns, term, other_ns):
        # present/hit 判定用の候補集合。TBは回路畳み込み＋設計台番号の両方を候補にし、
        # どちらかで結線していれば一致(加点のみ・従来の一致は保持＝退行ゼロ)。
        if ns.upper().startswith('TB'):
            cands = {('TB', _circ_num(other_ns) or _grp_circ(other_ns) or _circ_num(ns))}
            if _TB_EARTH_TERMCIRC:
                tc = _circ_num(term)
                if tc and tc != (_circ_num(other_ns) or _circ_num(ns)):
                    # 端子の回路(例 接地端子 '401E'→401)。接地TB:<回路>E→BOX 等、相手端点(BOX)に回路が
                    # 無い辺では node_primary が総称('TB','')に畳み、本番の接地ネット(端子回路で畳む
                    # ('TB','401')＝_mc_nodes が _circ_num(term) でキー化)と一致しない。端子回路を候補に
                    # 加え、本番が実際に繋いだ接地(回路E→接地箱BOX)を採点が正しく credit する。加点のみ=退行ゼロ。
                    cands.add(('TB', tc))
            if _TB_STRIP:
                m = re.match(r'TB-?(.+)$', ns, re.I)
                dai = m.group(1) if m else ''
                if dai and not re.match(r'^仮', dai):
                    cands.add(('TBS:' + dai, ''))
            return cands
        return {(ns, _fold_term(ns, term))}

    # 表示灯(色コード GL/RL/OL/WL/YL/PL/SL/BL)。末尾は数字(OL1)に加え、回路名付き(OL-EL1→OLEL1,
    # OL-AL1→OLAL1,OL-SPD1→OLSPD1=富士DR22F4M表示灯)も表示灯=リード+/-/?は製造任意=機器単位で畳む。
    _LAMP = re.compile(r'^(GL|RL|OL|WL|YL|PL|SL|BL)(\d|[A-Z])')
    # 遠方監視電圧検出器(R-RY)。canon後は 'RRYR<n>'。端子1/3は2相電圧の検出脚で対称＝機能等価
    # (どちらの脚にどの相でも検出動作は同一)。手本は盤により1/3が入れ替わる(_rry_wiring は 2→1/4→3
    # の一定規約で生成)ため、検出器端子を機器単位に畳んで一致させる(表示灯 _LAMP と同型・加点のみ・
    # device-levelは(ns,ft)ネットの上位集合＝hit単調非減少＝母体不変＝回帰ゼロ)。R-TR(=RTR・伝送
    # リレー)は対象外(^RRY に一致しない)。
    _RRY = re.compile(r'^RRY')
    # 選択(切替)SW 43/CS/COS/SS。canon後は '43104'/'43-104'/'CS…' 等。device-levelで畳む(上記 _SEL_DEVLEVEL)。
    _SEL = re.compile(r'^(43S?|CS|COS|SS)(?:\d|-|$)')
    # 補助リレー(RU4S/RU2S=AXR)。接点ピンが図面で解決不能→device-levelで畳む(上記 _AXR_DEVLEVEL)。
    # 全AXRリレー名(全盤DXF走査で確認: これらの名前は全てAXRリレーのコイル/接点=別機器と衝突なし。
    # 'OTHER'=PARTS/TYPE空は同一リレーの接点記号)。86X/52Xは0bc-166で検証済、他は0bc-167で盤別に検証。
    _AXR = re.compile(r'^(86X|52X1?|30X|28X|FX|BZX|ALX|LTX|ELX|SPDX|CX|TX)\d')
    # タイマ(MS4SC/MS4SY/MS4SF=TM)。接点未解決＋手本は各タイマ1接点のみ使用(瞬時/限時の別配線なし・裏取り済)→
    # device-levelで畳む(選択SW/AXRと同型)。素の'2'は他盤の21/27(保護リレー)と衝突し得るため除外。茂泉様承認(2026-12-15)。
    _TMR = re.compile(r'^(2T|2A|2B)\d')
    _BTN = re.compile(r'^(ON|OFF|BS|BT|PB|PBS|入|切)')
    _LET_NONCE = [0]
    # R-RY入力番号跨ぎの畳み(茂泉様確認): 同一遠方監視検出器の全R入力(RRYR*)が出現する本番ネットの
    # union。R入力は同ユニット内で等価(R17/R18、R19/R20は同じ位置)なので、手本のどのR番号端点も
    # 「R-RYに監視されている」ネット集合全体へ畳む。遮断器側は実番号固定=◎誤答ゼロ、union=加点のみ=回帰ゼロ。
    _rry_union = set()
    if _RRY_INPUT_FOLD:
        for _d, _ns in dev2nets.items():
            if _RRY.match(str(_d)):
                _rry_union |= _ns

    def ep_nets(ns, term, other_ns, _depth=0):
        # 集合表示灯F<<透過: F<<:<色端子>は1電気ノード。手本でそこに繋がる他機器(色はそのまま踏襲)の
        # 本番ネット和を返す(＝F<<の束ねを本番が再現しているか)。緩和のみ・本番ハーネス出力は不変。
        # _depth<1=透過は1段のみ(仲間機器のネット解決で更に透過しない=無限再帰/連鎖救済を防ぐ)。
        if _FXX_TRANSPARENT and str(ns) == 'F<<' and _depth < 1:
            _oth_r = _nsym(other_ns, _pa)
            _out = set()
            for (_ms, _mt) in _fxx_map.get(term, set()):
                if _ms == _oth_r:
                    continue
                _out |= ep_nets(_ms, _mt, '', _depth + 1)
            return _out
        # この端点が本番で現れるネット集合。TBは候補ノード群の和。空欄端子の表示灯/押ボタンは
        # 機器単位(端子不問)で照合する(手本は表示灯/押ボタンの端子を空欄で書く＝±側未指定・本番は+/-を付す)。
        if ns.upper().startswith('TB'):
            cs = node_cands(ns, term, other_ns)
            nn = [node2net[c] for c in cs if c in node2net]
            _res = set().union(*nn) if nn else set()
            if _TB_RELAY_TRANS and _depth < 1:
                # TB中継/集約端子台 透過: 同じTBノードに手本で繋がる仲間機器(=1電気ノード)の本番ネットを
                # 既存のTB畳み(_res)に"追加"(_res|=)。既存命中は保持=純加点・1段のみ。TB畳みが相手と別ネット
                # だった netgap(切102↔TB13 等=配置図のみの中継端子台)も、仲間が相手と同ネットなら救う。
                _oth_r2 = _nsym(other_ns, _pa)
                for (_ms, _mt) in _tb_relay_map.get((_nsym(ns, _pa), term), set()):
                    if _ms == _oth_r2:
                        continue
                    _res |= ep_nets(_ms, _mt, '', _depth + 1)
            return _res
        # 接触器52のaux接点: aux-NO同士/aux-NC同士は機能等価(同一52の別NO接点=OK・互換規約)。
        # 手本端子をNO/NCに分類し、本番が同一52を同種auxで出すネット集合へ畳む(主極1-6/コイルA1-A2/
        # 解決不能'?'は非対象=従来どおり)。NO↔NCは別マップ=畳まない(入替=不可)。device-level同様
        # (ns,ft)ネットの上位集合=hit単調非減少=母体不変=加点のみ=回帰ゼロ。
        if _CONTACTOR_AUX_FOLD and _CONT52.match(str(ns)):
            _r52 = _dev_resolve(ns)
            _k52 = _cp.function(str(term), str(ns))
            if _k52 == 'NO' and dev52_auxno.get(_r52):
                return set(dev52_auxno[_r52])
            if _k52 == 'NC' and dev52_auxnc.get(_r52):
                return set(dev52_auxnc[_r52])
        # 伝送ユニット(CPU/EEU/YTM/T-U/R-TR): 端子を役割(電源P/伝送信号S/伝送線C)で畳む。手本と図面で
        # 端子名が食い違っても(電源↔電源1/2, N1信号↔信号, EEU:4↔5等)、同じ役割どうしで一致させる。
        # 電源と信号は別役割=分離維持(バス跨ぎ誤一致なし=◎誤答ゼロ)。負荷/1次2次/接点入力等はNone=従来。
        _tu_extra = set()
        if _TU_ROLE_FOLD and _TU_DEV.match(str(ns)):
            _rtu = _TU_ROLE_OF(ns, term)
            if _rtu:
                _tu_extra = set(tu_role_nets.get((_dev_resolve(ns), _rtu), set())) | \
                            set(tu_role_nets.get((_nsym(ns, {}), _rtu), set()))
        ft_ = _fold_term(ns, term)
        # 【茂泉様確定2026-12】手本の端子が空＝製造任意(どの端子でも可)。この時はシステムの端子値
        # ('?'/空/+-/番号)を問わず機器単位で一致とみなす(表示灯/押ボタンに限らず全機器)。手本が空の端点は
        # 端子を所与とせず機器単位で照合。緩和のみ＝一致は単調非減少。
        # 表示灯(GL/RL/OL等)の端子 +/-/? は機能的に等価(インジケータの2リード・制御論理を持たない)。
        # 手本は '-'、本番は完成化で '?' を付す等で食い違い、集合表示灯の共通線(RL:-↔GL:-)が
        # present-miss になる(生産実測ではRL-GLは同一ネット＝実配線は正・端子名のみ食い違う測定
        # アーチファクト)。表示灯は機器単位で照合する(茂泉様確定2026-12・機能等価)。device-level は
        # (ns,ft_)ネットの上位集合＝hit単調非減少＝母体(node_primary)不変の加点のみ＝回帰ゼロ。
        if dev_level or ft_ == '' or (_LAMP_DEVLEVEL and _LAMP.match(str(ns))) or (_RRY_DEVLEVEL and _RRY.match(str(ns))) or (_SEL_DEVLEVEL and _SEL.match(str(ns))) or (_AXR_DEVLEVEL and _AXR.match(str(ns))) or (_TMR_DEVLEVEL and _TMR.match(str(ns))):
            # 『端子番号は入力済み』前提: 端子番号は所与とみなし機器単位で照合(診断用の上限)。
            # _dev_resolve=PARTS別名(1:1)＋略称部分一致で手本の人呼称を本番機器名へ正規化。
            # R-RY: R入力番号を跨いで畳む(全RRY*ネットのunion)。手本のどのR番号端点も同一検出器の
            # 監視ネット集合へ一致(R17/R18等は同位置=等価・茂泉様確認2026-12-24)。
            if _RRY_INPUT_FOLD and _RRY.match(str(ns)) and _rry_union:
                return set(_rry_union)
            dn_ = set(dev2nets.get(_dev_resolve(ns), set()))
            if dn_:
                return dn_
            # 渡り連結名(例 MCCB104.105)は構成機器の出現ネットを合算(どちらかが相手と同ネットで一致)。
            _cmb = _split_combo(ns)
            if len(_cmb) > 1:
                dnc = set()
                for c in _cmb:
                    dnc |= dev2nets.get(c, set())
                if dnc:
                    return dnc
            # 未解決の素ロケーター1文字は、その候補機器が全て本番生成済なら出現(被覆)として数える。
            # 文字→実機器の一意化が号線/相手回路で付かなかった残りでも、実機器はDCT地図の候補いずれか
            # ＝必ず生成済の実機器なので『両端点とも本番に在る(出現率)』の意味で present。ただし番号ネット
            # を持たせると実際のネット一致(recall)を水増しするため、一致には絡まない番号(('LET',文字))を返す
            # ＝present加点のみ・hit不変(◎誤答ゼロ・recallは正直なまま)。候補が1つでも未生成なら従来通り空。
            if dev_level:
                su = ns.upper()
                if re.fullmatch(r'[A-Z]', su) and su in letmap:
                    cands = {_nsym(v, {}) for v in letmap[su].values()}
                    if cands and all(c in dev2nets for c in cands):
                        _LET_NONCE[0] += 1
                        return {('LET', su, _LET_NONCE[0])}   # 毎回一意＝如何なる相手とも不一致(hit不変)
            return dn_
        out = set(node2net.get((ns, ft_), set()))
        if not out:
            # 渡り連結名(例 MCCB104.105:ALc)は構成機器の同端子ノードを合算(渡り=同ネット)。
            _cmb = _split_combo(ns)
            if len(_cmb) > 1:
                for c in _cmb:
                    out |= node2net.get((c, ft_), set())
        if not out and '.' in ft_:
            # 端子側の渡り連結名(例 ELCB:ALc.AXc=ALc接点とAXc接点を渡りで直結し集合警報母線へ)。
            # 各成分が文字を含む連結のみ分割する(No.1等の略記=数字のみ成分を含むものは除外)。渡り＝
            # 同ネットなので構成端子ノードを合算。緩和のみ＝単調非減少＝回帰ゼロ(◎誤答ゼロ)。
            parts = ft_.split('.')
            if len(parts) > 1 and all(p and re.search(r'[A-Z]', p) for p in parts):
                for p in parts:
                    out |= node2net.get((ns, p), set())
        out |= _tu_extra   # 伝送ユニット役割畳み(加点のみ=superset=回帰ゼロ)
        return out
    # 名前除き採点用: 各ネットに居る機器の型集合(同型が同ネットに居れば改名で結線が成立しうる)。
    _net_types = []
    if name_agnostic:
        for ns_ in nets:
            ts = set()
            for node in ns_:
                sym0 = node[0] if isinstance(node, tuple) else node
                if sym0 == 'TB':
                    ts.add('TB')
                elif isinstance(sym0, str):
                    ts.add(_base_type(sym0))
            _net_types.append(ts)

    def _na_rescue(na_, xnets_, nb_, ynets_):
        """名前除き救済: 片側未解決なら、解決側ネットに未解決側と同型の機器が居れば結線成立とみなす。
        両側未解決なら、同一ネットに両型が居れば成立とみなす(保守: 同型＋同ネット＝改名で一致可)。"""
        if xnets_ and not ynets_:
            u, rnets = nb_, xnets_
        elif ynets_ and not xnets_:
            u, rnets = na_, ynets_
        elif not xnets_ and not ynets_:
            ta2, tb2 = _base_type(na_), _base_type(nb_)
            return any(ta2 in _net_types[i] and tb2 in _net_types[i]
                       for i in range(len(_net_types)))
        else:
            return False
        tu = _base_type(u)
        # rnets には ep_nets が返す未解決ロケーターの番号無しセンチネル ('LET',文字,nonce) が混じる
        # 場合がある(タプル)。これは一致しない一意値=救済対象外のため整数ネット番号のみ走査する。
        return any(tu in _net_types[i] for i in rnets if isinstance(i, int))

    def _faithful_wires(path):
        # 真の等電位ネット(ft.nets)から、場外端点(F<</R-F/色-番号)を除いた在場メンバーを順チェーン
        # した辺集合を作る。これにより RL↔52:13 のような実機器どうしの接続が、場外端点の陰に隠れず
        # 直接辺として採点に乗る(位置ペアが号線内でマーカー/端子を無視して誤接続する不具合を解消)。
        # 空欄マーカー号線は ft.nets が従来の位置ペアを2点ネットで返す＝従来と同一(回帰ゼロ)。
        ws = []
        for net in ft.nets(path):
            ins = [m for m in net['ends'] if not is_ext(ft.endpoint_sym(m), m.get('term', ''))]
            for a, b in zip(ins, ins[1:]):       # 在場メンバーを順チェーン(真ネットの全結線を忠実に)
                ws.append({'type': net['type'], 'size': net['size'], 'color': net['color'], 'ends': [a, b]})
        return ws

    tot = hit = present = 0
    # 渡り(R-F/L-F)内訳: 図面から生成できる分(盤跨ぎ号線)と、図面に信号が無い設計情報分
    # (コネクタのピン割付=号線なし1ピン1機器)を正直に分離報告する。既存 tot/hit/present は不変
    # (渡りも従来どおり計上)＝回帰ゼロ。recall_core=(hit-hit_w)/(tot-tot_w) が『渡りを除いた
    # 生成可能母体』の実力(≒従来90.7%)。これは診断用の追加カウンタのみ(◎誤答ゼロ)。
    tot_w = hit_w = present_w = 0
    for fi, f in enumerate(sorted(glob.glob(os.path.join(seiban_dir, 'FromToデータ_*.txt'))), 1):
        try:
            wires = _faithful_wires(f) if _USE_NETS else ft.parse(f)
        except Exception:
            continue

        def resolve_one(sym, comp, hint_circ=None):
            s = sym.upper()
            # 手本が基を明記した locator(例 '1I'=基1の文字I / '1-A')は曖昧なし＝基キー地図で直接解決。
            # 基が書かれている時だけ使う(推測ゼロ)。素の単一文字(A)は従来どおり下の経路で解く。
            mb = re.fullmatch(r'(\d+)-?([A-Z])', s)
            if mb:
                lt = mb.group(2)
                try:
                    bk = int(mb.group(1))
                except Exception:
                    bk = None
                if bk is not None and lt in basemap and bk in basemap[lt]:
                    return basemap[lt][bk]
                return sym
            if not (re.fullmatch(r'[A-Z]', s) and s in letmap):
                return sym
            # 候補＝そのロケーター文字の実機器(本番出力に在るものを優先)
            vs = list(letmap[s].values())
            cands = [v for v in vs if _nsym(v, {}) in prod_syms] or vs
            if len(set(cands)) == 1:
                return cands[0]
            # (0) 号線(線番)が回路3桁を示すなら、その回路の候補を優先。集合警報盤(file例 18-6)は
            #     文字(A..Z,1A..)が各回路の警報リレー(30X等)を指し、号線=回路(101..509)。グローバル
            #     letmapの多数決では別回路(例 52X104)に誤解決するため、号線で一意化する(裏取り済)。
            if hint_circ:
                m = [c for c in cands if _circ_num(c) == hint_circ]
                if len(set(m)) == 1:
                    return m[0]
            # (1) 相手端点の回路と一致する候補(最も確実: M↔回路201の機器 → 86X201)
            cc = _circ_num(comp)
            if cc:
                m = [c for c in cands if _circ_num(c) == cc]
                if len(set(m)) == 1:
                    return m[0]
            # (2) 相手端点の盤(F/H配線シート)で一意化
            pan = dev_panel.get(_nsym(comp, {})) or dev_panel.get(_nsym(comp, lmap))
            if pan and pan in letmap[s] and letmap[s][pan] in cands:
                return letmap[s][pan]
            # (3) ファイルの盤(最後の手当て)
            if fi in letmap[s] and letmap[s][fi] in cands:
                return letmap[s][fi]
            return sym
        # 反復解決(多段伝播)：実機器を相手に持つ辺で各文字→実機器を投票で確定し、確定した文字を
        # 次段で"相手"として使って letter↔letter 辺も解く(ファイル内で同じ文字＝同じ実機器)。固定点まで。
        # 号線(線番)が回路3桁(101..509)なら、その回路の候補を優先ヒントにする(集合警報盤の文字一意化)。
        def _g_circ(g):
            return g if re.fullmatch(r'\d{3}', (g or '').strip()) else None
        # 号線(線番)が回路3桁を示す文字は、その回路の候補で一意に確定できるなら多数決より先にピン留め。
        # 集合警報盤(file例 18-6)は文字(A..Z)が各回路の警報リレー(30X)を指し、号線=回路。グローバル
        # letmapの多数決では別回路に誤解決する(E→52X104)ため、号線で確定＝正しい30Xへ解く(裏取り済)。
        gousen_pin = {}
        for w in wires:
            a, b = w['ends']
            ra, rb = ft.endpoint_sym(a), ft.endpoint_sym(b)
            for sym, hc in ((ra, _g_circ(a.get('gousen'))), (rb, _g_circ(b.get('gousen')))):
                s = sym.upper()
                if not (hc and re.fullmatch(r'[A-Z]', s) and s in letmap and s not in gousen_pin):
                    continue
                vs = [v for v in letmap[s].values() if _nsym(v, {}) in prod_syms] or list(letmap[s].values())
                m = [c for c in vs if _circ_num(c) == hc]
                if len(set(m)) == 1:
                    gousen_pin[s] = m[0]
        # 号線接頭の基番号(回路群)で文字を確定(DCT basemap使用)。集合警報の制御リレーは各回路で
        # 同じ文字(A-E)が別機器(30X1A/30X2A/30X3A)を指し、号線接頭(例 '1R1'/'1BZ'=回路群1)が基=回路群を
        # 示す。collapsed letmap(文字→単一機器)では別回路に誤解決するため、基が一意なら basemap で確定する
        # (基=図面の号線接頭・機器=DCT＝推測ゼロ)。3桁回路の gousen_pin があればそちらを優先(より具体的)。
        base_pin = {}
        for w in wires:
            a, b = w['ends']
            for sym, gg in ((ft.endpoint_sym(a), a.get('gousen')),
                            (ft.endpoint_sym(b), b.get('gousen'))):
                s = sym.upper()
                if not (re.fullmatch(r'[A-Z]', s) and s in basemap):
                    continue
                mb = re.match(r'(\d+)', str(gg or ''))
                if not mb:
                    continue
                bk = int(mb.group(1))
                if bk not in basemap[s]:
                    continue
                cand = _nsym(basemap[s][bk], {})
                if s in base_pin and base_pin[s] != cand:
                    base_pin[s] = None          # 同一文字が複数基=一意でない→ピンしない(安全)
                elif s not in base_pin:
                    base_pin[s] = cand
        base_pin = {k: v for k, v in base_pin.items() if v}
        _pin = dict(base_pin)
        _pin.update(gousen_pin)                  # 3桁回路の確定を優先
        letter_map = dict(_pin)
        for _ in range(6):
            vote = collections.defaultdict(collections.Counter)
            for w in wires:
                a, b = w['ends']
                ra, rb = ft.endpoint_sym(a), ft.endpoint_sym(b)
                for sym, comp, hc in ((ra, rb, _g_circ(a.get('gousen'))),
                                      (rb, ra, _g_circ(b.get('gousen')))):
                    comp_eff = letter_map.get(comp.upper(), comp)   # 解決済み文字は実機器として相手に使う
                    dev = resolve_one(sym, comp_eff, hc)
                    if dev != sym:
                        vote[sym.upper()][dev] += 1
            new_map = {s: c.most_common(1)[0][0] for s, c in vote.items() if c}
            new_map.update(_pin)                     # 号線ピン(基/3桁回路)は多数決に優先(確定を上書きさせない)
            if new_map == letter_map:
                break
            letter_map = new_map

        def resolve(sym, comp, hint_circ=None):
            s = sym.upper()
            # 手本の裸文字は『そのシート(=盤 fi)の割付』を最優先で実機器へ(茂泉様確定2026-12-21)。
            # 手本1枚=1盤で盤番号が自明なため、グローバル確定(letter_map)より盤固有(letmap[文字][fi])が正。
            # DCT無し製番(位置採番)のみ適用=DCT有りは手本の採番(DCT)で確定済み・従来維持(回帰ゼロ)。
            if (_SHEET_LETTER and _letmap_is_assign and re.fullmatch(r'[A-Z]', s)
                    and s in letmap and fi in letmap[s]):
                return letmap[s][fi]
            if re.fullmatch(r'[A-Z]', s) and s in letter_map:
                return letter_map[s]
            return resolve_one(sym, comp, hint_circ)
        for w in wires:
            a, b = w['ends']
            ra, rb = ft.endpoint_sym(a), ft.endpoint_sym(b)
            if is_ext(ra, a['term']) or is_ext(rb, b['term']):
                continue
            # 【LUGは採点対象(茂泉様の定義確認2026-11で見直し)】LUG=むき出し銅バー/大型端子台の
            # 共通接続点(DEVICE=Lug/LugTB/ﾜｲﾄﾞﾊﾞｰ)＝配線の接続場所であり、圧着端子(付属品R8-8)ではない。
            # 本番(main_circuit)がLUG配電バスを生成するので母体に含めて採点する(全13製番で回帰ゼロ実証)。
            # 注: 盤外形の外側に描かれた圧着端子(付属品)はLugでなく手本にも無いため元から非計上。
            if is_oversize(w):
                continue                       # 太物(≥8sq)=主回路=別工程(1人目)。境界は手本に合わせる
            rna = resolve(ra, rb, _g_circ(a.get('gousen')))
            rnb = resolve(rb, ra, _g_circ(b.get('gousen')))
            na = _nsym(rna, lmap)
            nb = _nsym(rnb, lmap)
            # 【2026-12-04】1:1別名(_pa: 主幹ELCB↔MCCB・PARTS人呼称→機器名)を通常端子辺の主経路にも適用。
            # 従来は空端子/dev_level経路(_dev_resolve)でしか別名化されず、負荷側端子(2/4/6)辺の
            # 手本ELCB-N が生成側MCCB-N に化けずpresent-gapになっていた(5-21058 ELCB110-113等)。
            na = _pa.get(na, na)
            nb = _pa.get(nb, nb)
            # さらに、生成側に無い非TB機器は『PARTS略称の部分一致(len≥4・一意)』だけ補う(例 手本
            # 'ﾀｲﾏﾕﾆｯﾄ'→機器YTM)。_dev_resolveの他ルール(SPD-分離器/範囲)は精密化でname_agnostic救済の
            # hitを露呈損失させ132を退行させたため入れない(0bc-93)。部分一致は正ネットに着地し退行なし。
            if na not in dev2nets and not na.upper().startswith('TB'):
                na = _partsub(rna, _pfull, dev2nets, na)
            if nb not in dev2nets and not nb.upper().startswith('TB'):
                nb = _partsub(rnb, _pfull, dev2nets, nb)
            # 【2026-12 item③】SPD分離器N↔SPDN: 手本は DEVICE='SPD'/NO='分離器N' と書く(採点で
            # 'SPD分離器N')。図面/生成は同一機器を 'SPD'/'SPD・分離器'(=SPDN)で持つ。生成側に 'SPDN'
            # が在るときのみ別名化(◎誤答ゼロ・生成在のみ)。name_agnostic 診断は 0bc-93 の退行回避で
            # 従来どおり不適用(公式②=name_agnostic Falseにのみ効かせる)。
            if not name_agnostic:
                na = _spd_sep_alias(na, dev2nets)
                nb = _spd_sep_alias(nb, dev2nets)
            xp = node_primary(na, a['term'], nb)
            yp = node_primary(nb, b['term'], na)
            if xp == yp:
                continue
            tot += 1
            _is_w = _SCORE_WATARI and (_is_watari_conn(na) or _is_watari_conn(nb)
                                       or _is_watari_conn(ra) or _is_watari_conn(rb))
            if _is_w:
                tot_w += 1
            if _WATARI_PANEL and _is_watari_conn(na) and not _is_watari_conn(nb):
                xnets = _watari_panel_nets(nb)         # 渡りコネクタ端=相手機器の盤で照合
            else:
                xnets = ep_nets(na, a['term'], nb)
            if _WATARI_PANEL and _is_watari_conn(nb) and not _is_watari_conn(na):
                ynets = _watari_panel_nets(na)
            else:
                ynets = ep_nets(nb, b['term'], na)
            if xnets and ynets:
                present += 1
                if _is_w:
                    present_w += 1
                if xnets & ynets:
                    hit += 1
                    if _is_w:
                        hit_w += 1
                elif _FUNC_BRIDGE and _fb_hit(na, nb):
                    hit += 1
                    if _is_w:
                        hit_w += 1
                elif _COLLECT_GAPS:
                    _LAST_GAPS.append(('netgap', na, a['term'], nb, b['term']))
            elif name_agnostic and _na_rescue(na, xnets, nb, ynets):
                # 名前除き: 同型機器が相手ネットに居る＝改名で結線が成立しうる(present+hit)。
                present += 1
                hit += 1
                if _is_w:
                    present_w += 1
                    hit_w += 1
            elif _COLLECT_GAPS:
                _LAST_GAPS.append(('present', na, a['term'], nb, b['term'],
                                   bool(xnets), bool(ynets)))
    _tot_c = tot - tot_w
    _hit_c = hit - hit_w
    return {'seiban': os.path.basename(seiban_dir.rstrip('/')),
            'truth': tot, 'present': present, 'hit': hit,
            'recall': hit / tot if tot else 0.0,
            # 渡り内訳(別掲): core=渡りを除いた生成可能母体(≒従来実力)、watari=渡りのみ。
            'truth_core': _tot_c, 'hit_core': _hit_c,
            'recall_core': _hit_c / _tot_c if _tot_c else 0.0,
            'truth_watari': tot_w, 'hit_watari': hit_w, 'present_watari': present_w,
            'recall_watari': hit_w / tot_w if tot_w else 0.0,
            'present_rate': present / tot if tot else 0.0}
