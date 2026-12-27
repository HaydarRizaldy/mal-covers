"""Build covers.css: sharper cover images (+ theme extras) for one MyAnimeList user's list.

MAL's list page shows 192x272 JPG covers. This writes one CSS rule per list entry that
points the card at MAL's own CDN in a larger WebP size instead. It also carries theme
extras (see EXTRA_CSS) and a few per-entry / per-list values that CSS can't compute:
"UPDATED" chips, your-score-vs-MAL, the list stats text and a score-distribution chart.

Note on the cascade: this file is @imported at the top of the MAL custom CSS, so on equal
specificity the theme wins. Overrides here therefore use a slightly more specific selector.

Usage: python generate.py [username] [output]   (stdlib only; Pillow, if installed, adds per-cover glow colours)
"""
import colorsys
import html
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

USER = sys.argv[1] if len(sys.argv) > 1 else "_HyZer"
OUT = sys.argv[2] if len(sys.argv) > 2 else "covers.css"
THEME = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "theme.css"), encoding="utf-8").read()
SIZE = "r/320x452"  # ~1.5x the 210x300 card; ~21 KB WebP. Use "" (original l-size) for full 2x.
PAGE = 300  # MAL's load.json page size
UPDATED_DAYS = 7  # entries changed within this many days get an "UPDATED" chip (anime only: manga has no updated_at)
# Bulk tag edit on 2026-11-10 bumped updated_at on ~212 entries; ignore changes up to the end of that run
# so the chip only marks real updates. (Harmless once 7 days have passed.)
UPDATED_NOT_BEFORE = 1794306500  # end of the bulk tag run (2026-11-10)
GEM_DIFF = 2.0  # your score this far above MAL's average turns the TOP RATED tab into "HIDDEN GEM"
UA = {"User-Agent": "mal-covers (github.com/HaydarRizaldy/mal-covers)"}

# Top-8 tags (by frequency in this list) -> validated dark categorical palette, fixed slot order
# (dataviz reference palette, dark column: worst adjacent CVD dE 8.4, normal-vision >= 15).
# Every tag also shows its name, so colour is never the only cue. Other tags stay neutral.
TAG_COLOURS = [("Romance", "#d55181"), ("Comedy", "#d95926"), ("School", "#199e70"), ("Shounen", "#c98500"),
               ("Seinen", "#3987e5"), ("Drama", "#008300"), ("Ecchi", "#9085e9"), ("Action", "#e66767")]
# Next 8 tags by frequency: the same palette in the same fixed order, but a hollow-ring icon (shape = secondary
# encoding, so no 9th hue is invented). The first 8 keep their colours (colour follows the tag).
TAG_RINGS = [("Fantasy", "#3987e5"), ("Harem", "#d95926"), ("Isekai", "#199e70"), ("Supernatural", "#c98500"),
             ("Sci-Fi", "#d55181"), ("Friendship", "#008300"), ("Slice of Life", "#9085e9"), ("Gore", "#e66767")]
# Banner quote under the name: one per day (the daily Action rebuilds covers.css), same for anime and manga.
# Edit freely; keep the attribution short so it fits on one line.
QUOTES = [
    ("A lesson without pain is meaningless.", "Edward Elric, Fullmetal Alchemist: Brotherhood"),
    ("People's dreams... never end!", "Marshall D. Teach, One Piece"),
    ("Fear is not evil. It tells you what your weakness is.", "Gildarts Clive, Fairy Tail"),
    ("If you win, you live. If you lose, you die. If you don't fight, you can't win!", "Eren Yeager, Attack on Titan"),
    ("Whatever you lose, you'll find it again. But what you throw away you'll never get back.", "Kenshin Himura, Rurouni Kenshin"),
    ("Power comes in response to a need, not a desire.", "Goku, Dragon Ball Z"),
    ("Hard work is worthless for those that don't believe in themselves.", "Naruto Uzumaki, Naruto"),
    ("Simplicity is the easiest path to true beauty.", "Seishuu Handa, Barakamon"),
    ("Life is not a game of luck. If you wanna win, work hard.", "Sora, No Game No Life"),
    ("The world isn't perfect. But it's there for us, doing the best it can.", "Roy Mustang, Fullmetal Alchemist"),
]
CHART_FILL = "hsl(243,32%,78%)"  # theme accent (Twilight Indigo lavender); single series -> single hue

# Theme extras that live here instead of the MAL custom CSS (which is near MAL's length cap).
EXTRA_CSS = """/* PERFORMANCE: avoid :has() wherever a plain selector can reach the target (it made every card re-check cost
   ~260 subtree searches); off-screen cards skip style/layout/paint entirely (content-visibility), so a global
   switch only restyles the cards on screen. overflow-clip-margin keeps tabs/glows that stick out of a card visible. */
body .list-item{content-visibility:auto;contain-intrinsic-size:auto 210px auto 300px;overflow-clip-margin:24px}
/* status stripe (ALL view) + progress bar (Current/Paused, every tab): drawn as an extra layer of the cover's fade
   overlay (.link::before). Colour comes from the status cell that precedes the image cell (no :has); --prog/--progOn
   are set on the cover link itself by the daily per-entry rule. */
body[data-query*='"status":7']{--allView:1}
.data.status:is(.watching,.reading)~.data.image{--statusColor:var(--current)}
.data.status.completed~.data.image{--statusColor:var(--completed)}
.data.status.onhold~.data.image{--statusColor:var(--paused)}
.data.status.dropped~.data.image{--statusColor:var(--dropped)}
.data.status[class*="planto"]~.data.image{--statusColor:var(--planned)}
body .data.image .link{background-image:none!important}
body .data.image .link::before{background:linear-gradient(to right,hsla(var(--statusColor,var(--accent)),calc(.95 * max(var(--progOn,0),var(--allView,0)))) var(--prog,100%),hsla(var(--text),calc(.18 * var(--progOn,0))) var(--prog,100%)) left bottom/100% 3px no-repeat,linear-gradient(to top,hsla(var(--bg),var(--imageFade)) 0,hsla(var(--bg),calc(var(--imageFade) * .6)) 20%,transparent 45%),var(--pvCover,none) center/cover no-repeat}
/* dim Plan-to-watch covers in the ALL view so watched entries stand out; full colour on hover */
.data.image{transition:filter calc(var(--timeItem)*2) var(--bezierFast)}
/* ...but only once something is not planned: on an all-planned list (manga, for now) it would just grey out everything */
@container card not style(--open:1){body[data-query*='"status":7']:has(.list-item .data.status:not([class*="planto"])) .list-item:not(:hover) .data.status[class*="planto"]~.data.image{filter:saturate(.3) brightness(.62)}}
/* UPDATED chip under the #number for recently changed entries */
.data.image::after{content:var(--updated,none);position:absolute;top:33px;left:12px;z-index:2;padding:1px 6px;background:hsl(var(--accent));border-radius:3px;box-shadow:0 1px 4px hsla(0,0%,0%,50%);color:hsl(var(--bg));font:bold 9.5px/14px var(--font);letter-spacing:1px}
/* your score vs MAL, in the hover info: "+2.6 above" / "MAL: 7.40" (per-entry --diff / --diffColor) */
body .data.mal_score::before{content:var(--diff,"") "MAL: ";color:hsl(var(--diffColor,var(--text)));white-space:pre-line}
/* PLANNED tab: show MAL score + season on the card face instead of the word "Planned" */
[data-query*='"status":6'] .list-item .data.score{display:none}
body[data-query*='"status":6'] .list-table .list-item .data.mal_score,.anime[data-query*='"status":6'] .list-item .data.season{position:absolute;left:12px;z-index:10;max-width:calc(100% - 70px);margin:0;opacity:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
/* body + .list-table: the theme's info-cell rule (.data:not(.status, .image, .type:not(...), ...), position:relative)
   has the same specificity as a plain [data-query] .list-item .data.mal_score and comes later, so it kept the score in
   the info column (on the card face at rest, on top of the rating row on hover) */
body[data-query*='"status":6'] .list-table .list-item .data.mal_score{bottom:12px}
.anime[data-query*='"status":6'] .list-item .data.season{bottom:29px}
.anime[data-query*='"status":6'] .list-item .data.title{padding-bottom:44px !important}
/* both stats lines (top + footer) show the SAME generated line: "Scores 1-10 [chart]  TV: ..., Episodes: ..."
   (refreshed daily). MAL's own footer text is hidden because it abbreviates "Eps", which CSS can't rewrite;
   its "More stats" link (the full table) stays, after the text. Both highlight on hover like the copyright. */
#footer-block{pointer-events:none}
#footer-block #copyright{pointer-events:auto}
body .list-unit .list-stats,body .list-unit .list-status-title .text{display:flex !important;flex-wrap:wrap;justify-content:center;align-items:center;row-gap:2px;height:auto;color:hsla(var(--text),50%);font-size:0 !important;line-height:16px;transition:color var(--timeText) var(--bezierFast)}
body .list-unit .list-stats:hover,body .list-unit .list-status-title .text:hover{color:hsla(var(--text),100%)}
body .list-unit .list-stats::before{content:var(--chartLabel,none);margin-right:14px;padding-right:110px;background:var(--scoreChart) right center/100px 14px no-repeat;font:12px/16px var(--font);white-space:nowrap}
body .list-unit .list-stats::after,body .list-unit .list-status-title .text::after{content:var(--statsText,none);max-width:100%;font:12px/16px var(--font);text-align:center}
body .list-unit .list-stats>span:not(:has(>a.floatRightHeader)){display:none}
body .list-unit .list-stats>span:has(>a.floatRightHeader){order:2;margin-left:12px}
body .list-unit .list-stats a.floatRightHeader{display:inline;float:none;padding:0;color:inherit;font:12px/16px var(--font);white-space:nowrap}
body .list-unit .list-stats a.floatRightHeader:hover{color:hsl(var(--textLinkHov))}
/* the top copy sits under the tabs */
body .list-block{padding-top:88px}
body .list-unit .list-status-title .text{position:absolute;top:42px;left:0;width:calc(var(--listW) - 40px);min-height:16px;pointer-events:auto;cursor:default}
/* the tabs' hidden 0px-font label text still takes a 30px line box that spills below each button and
   stole the mouse from the stats line; clip the buttons to their own box */
body #status-menu .status-button{overflow:hidden}
/* hidden gems: per-entry --topLabel/--gemRated/--gemToggle turn the TOP RATED tab into a lavender HIDDEN GEM tab */
body .data :is(.score-8,.score-9,.score-10)::after{content:var(--topLabel,"\\f005  TOP RATED")}
body .data .score-10{--rated:var(--gemRated,var(--goldRating))}
body .data .score-9{--rated:var(--gemRated,var(--silverRating));--toggle:var(--gemToggle,var(--toggleTopRatingSilver))}
body .data .score-8{--rated:var(--gemRated,var(--bronzeRating));--toggle:var(--gemToggle,var(--toggleTopRatingBronze))}
/* TOP RATED / HIDDEN GEM rim: drawn on the card itself (.data.image::before, same box and corner curve) instead of the
   theme's flat 6px-radius strip that sat above the card, so the line hugs the card's top edge and bends round its corners */
body .list-item:has(.data.score .score-10){--cardRated:var(--gemRated,var(--goldRating));--cardTop:visible}
body .list-item:has(.data.score .score-9){--cardRated:var(--gemRated,var(--silverRating));--cardTop:var(--gemToggle,var(--toggleTopRatingSilver))}
body .list-item:has(.data.score .score-8){--cardRated:var(--gemRated,var(--bronzeRating));--cardTop:var(--gemToggle,var(--toggleTopRatingBronze))}
body .data .score-label:is(.score-8,.score-9,.score-10)::before{content:none}
/* the tab hangs from the card's top edge (level with the favourite ribbon) instead of straddling it */
body .data .score-label:is(.score-8,.score-9,.score-10)::after{bottom:273px}
body .list-table .list-item .data.image::before{content:"";position:absolute;inset:0;z-index:4;border-radius:var(--cardR);pointer-events:none;visibility:var(--cardTop,hidden);
  box-shadow:inset 0 2px 0 hsla(var(--cardRated,var(--accent)),.9),inset 0 8px 8px -6px hsla(var(--cardRated,var(--accent)),.55),0 -3px 8px -4px hsl(var(--cardRated,var(--accent)))}
/* keyboard: show a card's details while anything inside it has focus, like hover does */
.list-item :focus-visible{outline:2px solid hsl(var(--accent));outline-offset:2px;border-radius:3px}
/* reduced motion: no card zoom, blur, slide or scroll glide; state changes stay as short fades (delays kept, so the click latches still work) */
@media (prefers-reduced-motion:reduce){
body .list-table>tbody.list-item{transform:none!important}
@container card style(--open:1){body .list-item.list-item .data.image .link{filter:none}}
@container card style(--open:1){body .list-item.list-item .data.image .link::before{filter:brightness(var(--imageBrightnessHov)) opacity(var(--imageBrightnessHov))}}
body .more-content,body .notes .text,body .notes textarea{-webkit-backdrop-filter:none!important;backdrop-filter:none!important}
*,*::before,*::after{transition-duration:.15s!important;animation-duration:.01ms!important;animation-iteration-count:1!important}
body,body .list-table,body .list-table>tbody.list-item{transition-duration:0s!important} /* the click latches: a quick click would end mid-fade and be lost */
body .list-table .list-item .data.image .link::after,body .list-table .list-item .data.image .link img{transform:none!important}
body .list-menu-float,body .list-menu-float::after{transition:none!important}
html,html:has(#status-menu .status-button.on:active){scroll-behavior:auto!important}}
/* smoother owner user menu: slide with transform (GPU) instead of animating `left` (re-layout every frame),
   and fade the full-screen dim layer with opacity instead of repainting its background colour each frame.
   With a transform on the menu its fixed hamburger icon becomes relative to the menu, so the icon is counter-
   translated by the same amount on the same timing (transition: inherit) and stays still at the top-left. */
body .list-menu-float{left:0;transform:translateX(-228px);will-change:transform;transition:transform var(--timeMenu) var(--bezierSmooth) var(--delayMenu)}
body .list-menu-float:hover{transform:none;transition-delay:0s}
body .list-menu-float::after{top:-42px;transform:translateX(228px)}
body .list-menu-float:hover::after{transform:none}
body #list-container::after{background:hsla(0,0%,0%,78%);opacity:0;will-change:opacity;transition:opacity var(--timeMenu) var(--bezierSmooth) var(--delayMenu)}
body .list-menu-float:hover~#list-container::after{opacity:1;transition-delay:0s}
body .list-unit .loading-space{pointer-events:none}
/* ENG / JP title slider next to Order. It reuses MAL's hidden "Stats" button (#show-stats-button):
   its <i> = ENG half, the link's ::before = JP half, ::after = the sliding knob. No JS, so the choice is a
   CSS latch on a registered number --en (0 = JP, 1 = ENG): clicking a half sets it at once, and the way back
   is delayed a day, so it holds. It inherits, so cards MAL loads later follow it. Not remembered on reload.
   (Nested :has() is invalid, so JP = "link active" and ENG wins by specificity when its <i> is active.) */
@property --en{syntax:'<number>';inherits:true;initial-value:0}
@property --fav{syntax:'<integer>';inherits:true;initial-value:0}
/* two latches share body's transition list (an explicit OFF sets -1, not 0: if it set 0, the same value the
   pending day-long transition is heading to, the browser would keep that transition and never apply the click): each click rule makes only ITS property instant and keeps the other's
   day-long delay listed, so switching language never resets favourites-first (and vice versa) */
body{--en:0;--fav:0;transition:--en 0s 86400s,--fav 0s 86400s}
/* effective on/off values (an explicit OFF is stored as -1, see above). Language defaults to ENG (the owner's
   MAL shows English titles): --E is 1 until the JP half has been clicked (-1). */
body{--E:calc(1 - max(-1 * var(--en),0));--F:max(var(--fav),0)}
body:has(#show-stats-button:active){--en:-1;transition:--en 0s,--fav 0s 86400s}
body:has(#show-stats-button i:active){--en:1;transition:--en 0s,--fav 0s 86400s}
/* favourites-first, chosen from the Order menu: Brink-hidden header cells reused as two menu items
   ("#" cell = "Favourites first", empty status cell = "Default order"); they are plain text, so clicks do nothing in MAL */
body:has(.list-table-header .header-title.number:active){--fav:1;transition:--en 0s 86400s,--fav 0s}
body:has(.list-table-header .header-title.status:active){--fav:-1;transition:--en 0s 86400s,--fav 0s}
body .list-item:has(.data.tags a[href*="=Favourite"]){order:calc(-1 * var(--F))}
body .list-table .list-table-header .header-title:is(.number,.status){display:block !important;order:-1;font-size:0 !important;cursor:pointer}
body .list-table .list-table-header .header-title:is(.number,.status)::before{display:block;height:32px;padding:0 8px;border-left:2px solid hsl(var(--btn));border-right:2px solid transparent;color:hsl(var(--text));font:13px/30px var(--font);text-align:center;white-space:nowrap;transition:all var(--timeButton) var(--bezierFast)}
body .list-table .list-table-header .header-title.number::before{content:"\\f004  Favourites first";background:hsla(var(--accent),calc(.22 * var(--F)));border-left-color:hsla(var(--accent),var(--F))}
body .list-table .list-table-header .header-title.status::before{content:"Default order";background:hsla(var(--accent),calc(.22 - .22 * var(--F)));border-left-color:hsla(var(--accent),calc(1 - var(--F)))}
body .list-table .list-table-header .header-title.status{border-bottom:1px solid hsla(var(--text),.12)}
body .list-table .list-table-header .header-title:is(.number,.status):hover::before{background:hsla(var(--btnLight));border-left-color:hsl(var(--btnAccent))}
body .data.title .link{font-size:calc(13px - 13px * var(--hasEn,0)) !important}
/* long titles: three lines with an ellipsis at rest, in full on hover. The clamp is on the ENG / JP text itself:
   MAL's own title is hidden at font-size 0, and an ellipsis on the link would inherit that size */
body .data.title .link{line-height:calc(18px - 18px * var(--hasEn,0))}
body .data.title .link::before,body .data.title .link::after{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
body .data.title .link::before{line-height:calc(18px * var(--E))}
body .data.title .link::after{line-height:calc(18px - 18px * var(--E))}
@container card style(--open:1){body .list-item.list-item .data.title .link{max-height:none}}
@container card style(--open:1){body .list-item.list-item .data.title .link::before,body .list-item.list-item .data.title .link::after{-webkit-line-clamp:none}}
body .data.title .link::before{content:var(--tEn,"");font-size:calc(13px * var(--E))}
body .data.title .link::after{content:var(--tJp,"");font-size:calc(13px - 13px * var(--E))}
body .list-unit .list-status-title .stats{display:block}
body .list-unit .list-status-title .stats{display:block}
body .list-unit .list-status-title .stats #show-stats-button{position:absolute;top:0;left:calc(178px + 0.07 * (var(--listW) - 980px));display:flex !important;align-items:stretch;width:calc(94px + 0.035 * (var(--listW) - 980px));height:32px;padding:0;margin:0;background:linear-gradient(225deg,hsla(var(--btnLight)) 20px,hsl(var(--btn)) 20px) hsl(var(--btn)) !important;border:2px solid hsl(var(--btn));border-radius:3px;box-shadow:-0.5px 0.7px 2.1px hsla(0,0%,0%,35%);font-size:0;isolation:isolate;overflow:hidden;gap:0;cursor:pointer;transition:border-color var(--timeButton) var(--bezierFast)}
body .list-unit .list-status-title .stats #show-stats-button:hover{border-color:hsl(var(--btnAccent))}
/* flags instead of text (UK = English, Japan = Japanese); the inactive one is greyed out. Fonts pinned because the
   Font Awesome legacy CSS forces its icon font on <i> with !important (that is why ENG and JP looked different) */
body #show-stats-button i,body #show-stats-button::before{content:"";flex:1;display:block;font-family:var(--font) !important;-webkit-font-smoothing:auto;font-size:0;transition:filter var(--timeButtonLarge) var(--bezierSmooth)}
body #show-stats-button i::before{content:"" !important;font-family:var(--font) !important}
body #show-stats-button i{order:0;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 60 30'%3E%3CclipPath id='s'%3E%3Crect width='60' height='30'/%3E%3C/clipPath%3E%3CclipPath id='t'%3E%3Cpath d='M30,15h30v15zv15h-30zh-30v-15zv-15h30z'/%3E%3C/clipPath%3E%3Cg clip-path='url(%23s)'%3E%3Cpath d='M0,0v30h60v-30z' fill='%23012169'/%3E%3Cpath d='M0,0L60,30M60,0L0,30' stroke='%23fff' stroke-width='6'/%3E%3Cpath d='M0,0L60,30M60,0L0,30' clip-path='url(%23t)' stroke='%23C8102E' stroke-width='4'/%3E%3Cpath d='M30,0v30M0,15h60' stroke='%23fff' stroke-width='10'/%3E%3Cpath d='M30,0v30M0,15h60' stroke='%23C8102E' stroke-width='6'/%3E%3C/g%3E%3C/svg%3E") center/cover no-repeat;filter:brightness(calc(.35 + .65 * var(--E))) saturate(calc(.4 + .6 * var(--E)))}
body #show-stats-button::before{order:1;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 30 20'%3E%3Crect width='30' height='20' fill='%23fff'/%3E%3Ccircle cx='15' cy='10' r='6' fill='%23bc002d'/%3E%3C/svg%3E") center/cover no-repeat;filter:brightness(calc(1 - .65 * var(--E))) saturate(calc(1 - .6 * var(--E)))}
body #show-stats-button::after{content:none}
/* at mid widths the centred tab row would run into the switch: pad its left side so the tabs sit in the free space
   between the switch and the search box. Padding (not position/left) keeps the search box where Brink puts it. */
@media (min-width:927px) and (max-width:1150.4px){body #status-menu .status-menu{padding-left:124px;pointer-events:none}body #status-menu .status-menu>*{pointer-events:auto}body #status-menu .status-button{padding:0 5px}body #status-menu .status-button::before{font-size:13px}}
@media (min-width:1150.5px) and (max-width:1373.9px){body #status-menu .status-menu{padding-left:115px;pointer-events:none}body #status-menu .status-menu>*{pointer-events:auto}}
/* scrolled (sticky tab bar): keep the slider in the bar. The title block gets back the full height Brink's
   "Small Adjustments" took away (so its sticky .stats row can follow the page) but lets clicks through; only
   Filters and the top stats line fade out. */
body .list-unit .list-status-title{height:calc(100% - 22px) !important;pointer-events:none}
body .list-unit .list-status-title .stats{pointer-events:auto}
body #status-menu.fixed~.list-block .list-status-title{opacity:1;translate:none}
body #status-menu.fixed~.list-block .list-status-title .stats{top:10px}
body #advanced-options-button,body .list-unit .list-status-title .text{transition:opacity var(--timeMenu) var(--bezierFast),color var(--timeText) var(--bezierFast)}
body #status-menu.fixed~.list-block .list-status-title .text{opacity:0;pointer-events:none}
/* Filters and Order stay in the sticky bar too (user request), so the scrolled bar is the same row as the
   unscrolled one: Filters / Order / flags / tabs / search, all level with the tabs. Brink fades Order out;
   here its button (tbody::before, sticky) sticks at the tab row and its menu sticks flush under it (top 42px,
   no gap, so the pointer can move from button to menu without the hover breaking). Centring moves from
   left:50% to margin-left:50%, because left/top act as sticky thresholds. ≤926px the bar is one tight row,
   so Filters and Order stay hidden there when scrolled. */
@media (min-width:927px){
body #status-menu.fixed~.list-block .list-table>tbody:first-of-type{opacity:1;translate:none}
body #status-menu.fixed~.list-block .list-table>tbody:first-of-type::before{top:10px}
body #status-menu.fixed~.list-block .list-table .list-table-header{position:sticky;top:42px;left:auto;margin-left:50%}}
@media (max-width:926px){body #status-menu.fixed~.list-block #advanced-options-button{opacity:0;pointer-events:none}}
/* stronger, longer faint fade behind the sticky bar: drawn inside the list's layer (under the slider, over the cards) instead of
   Brink's faint gradient on #status-menu, which painted over the slider */
/* header band: solid behind the tab row, short fade below; it sits above hovered cards (170) and the hover dim (150),
   with the in-list controls (stats/flags/Filters 181, Order 182) above it, so cards always slide BEHIND the header */
body .list-unit::before{content:"";position:fixed;top:0;left:0;right:0;z-index:180;height:92px;background:linear-gradient(to bottom,hsl(var(--bg)) 0,hsl(var(--bg)) 58px,hsla(var(--bg),.75) 70px,hsla(var(--bg),0) 100%);opacity:0;pointer-events:none;transition:opacity var(--timeMenu) var(--bezierFast)}
body .list-block .list-unit .list-status-title{z-index:181}
body .list-block .list-table>tbody:first-of-type{z-index:182}
body #status-menu.fixed~.list-block .list-unit::before{opacity:1}
body #status-menu.fixed::after{opacity:0}
/* search box stays in the sticky tab bar when scrolled (Brink fades it out), level with the tabs */
body #status-menu.fixed .search-container{opacity:1;translate:none}
/* cinematic banner: shorter than Brink's 30vw, framed a little higher, with the owner's name (Dela Gothic One) and the day's quote
   (--bannerQuote: quote, line break, attribution) over a bottom fade into the page */
body #cover-image-container{height:clamp(250px,24vw,420px) !important;min-height:0 !important;max-height:none !important}
body #cover-image{object-position:50% 28%}
body .list-block{min-height:calc(100vh - (42px + clamp(250px,24vw,420px))) !important}
body #cover-image-container::before{content:var(--bannerName,none);position:absolute;left:max(16px,calc(50% - var(--listW) / 2 + 28px));bottom:66px;z-index:1;color:#fff;font:400 clamp(28px,2.6vw,40px)/1 "Dela Gothic One",var(--font);letter-spacing:1px;text-shadow:0 2px 14px hsla(0,0%,0%,.75);pointer-events:none}
/* the name behaves like the daily quote: no fade, it just scrolls away with the banner and passes under the sticky
   bar. z-index 1 = above the banner image; MAL's fixed header is lifted from z 1 to 2 so the name passes under it
   (the list layer, .list-block z 2, comes later in the page and still covers the header as before). The old z 3
   painted over the bar, which is why the name used to fade out early. */
body .header{z-index:2}
/* the status-coloured line on top of the tab menu (theme: #status-menu:before, 2px) rides with the sticky bar: the
   stuck bar sits at top:-12px, which hid it above the screen, so it moves down 12px to the screen's top edge */
@container style(--stuck:1){body #status-menu:not(.u)::before{top:12px}}
body #cover-image-container::after{content:var(--bannerQuote,"");display:flex;align-items:flex-end;box-sizing:border-box;padding:0 16px 14px max(18px,calc(50% - var(--listW) / 2 + 30px));color:hsla(0,0%,100%,.88);font:italic 14px/1.45 var(--font);letter-spacing:.3px;text-align:left;white-space:pre-wrap;text-shadow:0 1px 8px hsla(0,0%,0%,.8);background:linear-gradient(to top,hsla(var(--bg),.8),hsla(var(--bg),0) 60%),radial-gradient(ellipse farthest-corner at center top,transparent 66.6667%,hsla(var(--bg),var(--bannerVignetteOpacity)))}
/* the bar freezes as one aligned row. Brink stuck the tabs at 0 and Order at 22px but the flags + Filters row
   (.stats) at 43px, then MAL's script added .fixed (in the owner's 75%-zoomed browser ~700px late) and
   everything snapped to new offsets, so for that stretch Filters / Order / flags sat 21px below the tabs.
   >=927px: every control now rides up with the page and freezes in the same pixel, centred on y26: the bar
   sticks at -12px with its padding unchanged, .stats and the Order button stick at 10px. The look of the stuck
   state (fade, title line hidden, Order menu sticky) follows --stuck, which a scroll-driven animation flips
   to 1 at that same pixel (.list-block's top = the bar's natural spot, 12px past the top of the window);
   <=926px the bar changes from two rows to one, so it snaps there at the moment the bar sticks. The .fixed
   rules are repeated under a style query on --stuck with :not(.u) standing in for .fixed (same specificity).
   Browsers without scroll timelines or style queries (Firefox) keep MAL's .fixed timing. */
@property --stuck{syntax:'<integer>';inherits:true;initial-value:0}
@keyframes hz-stuck{from{--stuck:0}to{--stuck:1}}
html{timeline-scope:--hzBar;animation:hz-stuck linear both;animation-timeline:--hzBar;animation-range:exit-crossing 12px exit-crossing 13px}
body .list-block{view-timeline:--hzBar block}
@media (min-width:927px){
body #status-menu,body #status-menu.fixed{top:-12px;padding:17px 0 0}
body .list-unit .list-status-title .stats,body .list-table>tbody:first-of-type::before{top:10px}}
@media (max-width:926px){html{animation-range:exit-crossing 0px exit-crossing 1px}}
@container style(--stuck:1){
body #status-menu:not(.u)~.list-block .list-status-title{opacity:1;translate:none}
body #status-menu:not(.u)~.list-block .list-status-title .stats{top:10px}
body #status-menu:not(.u)~.list-block .list-status-title .text{opacity:0;pointer-events:none}
body #status-menu:not(.u)~.list-block .list-unit::before{opacity:1}
body #status-menu:not(.u) .search-container{opacity:1;translate:none}}
@media (min-width:927px){@container style(--stuck:1){
body #status-menu:not(.u)~.list-block .list-table>tbody:first-of-type{opacity:1;translate:none}
body #status-menu:not(.u)~.list-block .list-table .list-table-header{position:sticky;top:42px;left:auto;margin-left:50%}}}
/* back to top: MAL's status tabs are plain links, so the active tab's ::after becomes a fixed button that follows
   its own link back to the top of the current view. MAL custom CSS can't run JS and the DOM has no scroll-to-top
   control (all href="#" are Vue-handled), so this reloads the page — but keeps the same tab. High specificity is
   needed because the theme sets content:none on every tab's ::after. */
@container style(--stuck:1){
body[data-query*='"status":7'] #status-menu .status-button.all_anime::after,
body[data-query*='"status":1'] #status-menu .status-button.watching::after,
body[data-query*='"status":1'] #status-menu .status-button.reading::after,
body[data-query*='"status":2'] #status-menu .status-button.completed::after,
body[data-query*='"status":3'] #status-menu .status-button.onhold::after,
body[data-query*='"status":4'] #status-menu .status-button.dropped::after,
body[data-query*='"status":6'] #status-menu .status-button.plantowatch::after,
body[data-query*='"status":6'] #status-menu .status-button.plantoread::after{
content:"\\f077";position:fixed;left:auto;right:22px;bottom:22px;z-index:160;display:grid;place-items:center;box-sizing:border-box;
width:42px;height:42px;border:1px solid hsla(var(--accent),.45);border-radius:50%;
background:hsla(var(--bgAlt),.85);color:hsl(var(--accent));box-shadow:0 6px 20px hsla(0,0%,0%,.45);
font:14px/1 "FontAwesome 4";text-shadow:none;text-decoration:none;opacity:.88;
transition:transform var(--timeButton) var(--bezierFast),box-shadow var(--timeButton) var(--bezierFast),opacity var(--timeButton) var(--bezierFast)}
body[data-query] #status-menu .status-button:hover::after{opacity:1;transform:translateY(-3px);box-shadow:0 9px 26px hsla(0,0%,0%,.55)}}
/* ...and it scrolls instead of reloading: while the active tab is pressed the root becomes a mandatory snap
   container whose only snap area is the banner, so the browser re-snaps to the top. The button also stops taking
   the pointer while pressed, so the release lands on something else and no click (= no navigation) fires. */
#cover-image-container{scroll-snap-align:start;scroll-margin-top:100px}
html:has(#status-menu .status-button.on:active){scroll-snap-type:y mandatory;scroll-behavior:smooth}
body[data-query] #status-menu .status-button.on:active::after{pointer-events:none}
/* open card: a separate sharp cover card at its original size floats BESIDE the open card, whose
   own cover blurs into a backdrop for its readable details, and the rest dims. The preview is attached to the
   direct image link, so generated per-entry data uses the same href selector as the cover itself instead of
   creating one relational :has() selector per card. Only transform/opacity animate — no visibility toggling,
   which would cut the fade-out short. --pvCover is inherited by the link pseudo-element. */
/* Brink's permanent transform:scale(.95) is a containing block; neutralise it so the cover can sit beside the card.
   The image cell normally clips its cover, so it becomes overflow-visible only while its card is hovered. */
/* Keep the image cell paintable before hover; otherwise content-visibility:auto can make the pseudo-cover
   appear only after it has already reached its final opacity/position, which looks like an instant pop. */
body .list-item .data.image{content-visibility:visible}
/* click to open. --open (per card) and --any (on the table: is some card open?) are latched like the flag switch: a press
   sets them at once, and the way back to the resting value is delayed a day. Pressing a card opens it and closes the others;
   pressing anywhere else, or the X (.data.status), closes it
   (-1, not 0: a held transition already heads for 0, so a second 0 would not interrupt it); pressing a title or a MAL popup changes nothing.
   Keyboard focus opens a card too. Everything that shows the details asks "@container card style(--open:1)".
   content-visibility is latched the same way: `auto` clips the side cover, and a card cannot query its own state
   (a card opened once keeps `visible`, which only costs its off-screen skipping). */
@property --open{syntax:'<integer>';inherits:true;initial-value:0}
@property --any{syntax:'<integer>';inherits:true;initial-value:0}
body .list-table{--any:0;container-name:grid;transition:--any 0s 86400s}
body .list-table>tbody.list-item{--open:0;container-name:card;cursor:pointer;z-index:calc(1 + 169*max(0,var(--open)));transform:scale(calc(1 + .02*max(0,var(--open))));
  transition:transform calc(var(--timeItem)*1.6) var(--bezierSmooth),--open 0s 86400s,content-visibility 0s 86400s allow-discrete}
body .list-table>tbody.list-item:hover{z-index:calc(2 + 168*max(0,var(--open)));transform:scale(1.02)}
body:has(.list-item :focus-visible) .list-table>tbody.list-item:not(:has(:focus-visible)),
:root:active:not(:has(.data.title .link:active,:where(#list-container)~:not(footer):active)) body .list-table>tbody.list-item:not(:active),
body .list-table>tbody.list-item:has(.data.status:active){--open:-1;transition:transform calc(var(--timeItem)*1.6) var(--bezierSmooth),--open 0s}
body .list-table>tbody.list-item:is(:active:not(:has(.data.status:active,.data.title .link:active)),:has(:focus-visible):not(:has(.data.status:active))){--open:1;content-visibility:visible;
  transition:transform calc(var(--timeItem)*1.6) var(--bezierSmooth),--open 0s,content-visibility 0s allow-discrete}
:root:active:not(:has(.data.title .link:active,:where(#list-container)~:not(footer):active)) body .list-table{--any:-1;transition:--any 0s}
:root body .list-table:has(.list-item:active,.list-item :focus-visible):not(:has(.data.status:active,.data.title .link:active)){--any:1;transition:--any 0s}
/* a closed card only takes the press that opens it, plus its title link; its details are there but invisible */
@container card not style(--open:1){body .list-item .list-table-data *,body .list-item .more-info *{pointer-events:none!important}body .list-item .list-table-data .data.title .link{pointer-events:auto!important}}
/* the details ignore the pointer for a moment after opening, so a double click on the cover cannot land on a tag link */
@keyframes hz-arm{from{pointer-events:none}}
@container card style(--open:1){body .list-item .list-table-data .data *{animation:hz-arm .35s step-end}}
/* open: the side cover's area belongs to the card (it would otherwise press the card underneath), with an X in its corner.
   The X is MAL's empty status cell, which the trophy badge uses while the card is closed. */
@container card style(--open:1){
body .list-table>tbody.list-item::before{content:"";position:absolute;top:0;left:var(--sL,100%);right:var(--sR,auto);margin:var(--sM,0 0 0 12px);width:208px;height:297px;z-index:19;cursor:default}
body .list-table .list-item .list-table-data .data.status{display:block!important;position:absolute!important;top:8px!important;left:var(--xL,390px);right:auto!important;z-index:20!important;box-sizing:border-box;width:28px!important;height:28px!important;padding:0!important;border:1px solid hsla(var(--accent),.45)!important;border-radius:50%!important;background:hsla(var(--bg),.82)!important;box-shadow:0 2px 8px hsla(0,0%,0%,.5)!important;opacity:1!important;pointer-events:auto!important;cursor:pointer!important;transition:background .15s,scale var(--timeButton) var(--bezierFast)!important}
body .list-table .list-item .list-table-data .data.status::before{content:"\\f00d"!important;display:block!important;color:hsl(var(--text))!important;font:14px/26px "FontAwesome 4"!important;text-align:center;text-shadow:none}
body .list-table .list-item .list-table-data .data.status:hover{background:hsl(var(--accent))!important}
body .list-table .list-item .list-table-data .data.status:hover::before{color:hsl(var(--bg))!important}
body .list-table .list-item .list-table-data .data.status:active{scale:.94}}
body .list-item:hover .data.image{overflow:visible;background-clip:padding-box}
@container card style(--open:1){body .list-item.list-item .data.image{overflow:visible;z-index:1;background-clip:padding-box}}
/* glow in the cover's own dominant colour (--pvGlow, computed at build time; accent when the cover is grey) */
body .list-item:hover .data.image .link{box-shadow:0 0 0 1px hsla(var(--pvGlow,var(--accent)),.6),0 0 18px 3px hsla(var(--pvGlow,var(--accent)),.45)}
@container card style(--open:1){body .list-item.list-item .data.image .link{box-shadow:0 0 0 1px hsla(var(--pvGlow,var(--accent)),.6),0 0 18px 3px hsla(var(--pvGlow,var(--accent)),.45)}}
body .list-item .data.image .link::after{
  /* beside the card, top edges level; the side is chosen below by column */
  content:"";position:absolute;left:var(--sL,100%) !important;right:var(--sR,auto);top:0;box-sizing:border-box;
  margin:var(--sM,0 0 0 12px);width:208px !important;height:297px !important;border-radius:10px;
  background:var(--pvCover,none) center/cover no-repeat !important;
  box-shadow:0 14px 34px hsla(0,0%,0%,.6),0 0 0 1px hsla(var(--pvGlow,var(--accent)),.6),0 0 18px 3px hsla(var(--pvGlow,var(--accent)),.45);
  z-index:160;pointer-events:none;opacity:0;transform:translateX(var(--sX,-56px)) scale(.96);transform-origin:center;
  will-change:opacity,transform;
  transition:opacity .2s ease-out,transform .2s ease-out !important
}
/* cards in the right half of a row get the cover on their left (generated from GRID_COLUMNS below) */
/*@side-covers*/
/* dim while a card is open: every OTHER card fades its own overlay in, so switching cards cross-fades instead of snapping.
   The overlay reaches 16px above the card so the TOP RATED tab dims too; over the gap it is bg-on-bg, i.e. invisible. */
body .list-table>tbody.list-item::after{content:"";position:absolute;inset:-16px 0 0 -8px;z-index:60;border-radius:var(--cardR);
  background:hsla(var(--bg),.62);pointer-events:none;opacity:0;transition:opacity .3s cubic-bezier(.4,0,.2,1)}
@container grid style(--any:1){@container card not style(--open:1){body .list-table>tbody.list-item::after{opacity:1;transition:opacity .4s cubic-bezier(.4,0,.2,1)}}}
/* slow entrance, quick exit */
@container card style(--open:1){body .list-table>tbody.list-item.list-item .data.image .link::after{opacity:1;transform:translateX(0) scale(1);transition:opacity .55s ease-out .05s,transform .8s cubic-bezier(.25,.6,.3,1) !important}}
/* the hovered card's cover becomes a blurred backdrop; its details stay sharp and readable */
@container card style(--open:1){body .list-item.list-item .data.image .link{filter:none;background-image:none!important}}
/* rounded cards, resting and hovered: one radius for the cell, MAL's own <img> (unclipped while hovered, it was the
   square edge), the cover layer and the floating side cover. The link itself is not clipped — that would cut off
   its ::after side cover. */
:root{--cardR:12px}
body .list-table .list-item .data.image,body .list-table .list-item:hover .data.image{border-radius:var(--cardR)!important}
body .list-table .list-item .data.image .link{border-radius:var(--cardR)!important}
body .list-table .list-item .data.image img,body .list-table .list-item .data.image .link::before{border-radius:var(--cardR)!important;clip-path:inset(0 round var(--cardR))}
body .list-table .list-item .data.image .link::after{border-radius:var(--cardR)}
body .list-table .list-item .data.title{border-radius:0 0 var(--cardR) var(--cardR)!important}
@container card style(--open:1){body .list-item.list-item .data.image .link::before{filter:blur(7px) brightness(.5) saturate(.8)}}
/* The theme deliberately leaves .data.title at z-index:auto for its notes panel. Raise it on hover so the
   anime title remains above the image backdrop, while the floating cover stays beside the card. */
@container card style(--open:1){body .list-item.list-item .data.title{z-index:12!important;opacity:1!important;visibility:visible}}
/* z 12 (not 6) so the NOTES panel inside the title cell layers above the tags column (z 10); the score/progress
   cells that sit inside the title's area stay on top of it */
@container card style(--open:1){body .list-item.list-item :is(.data.score,.data.progress){z-index:14}}
/* NOTES toggles like MORE: while the panel is open, an invisible close target (the #number cell's ::after) sits
   exactly over the NOTES label, latched with the same day-long visibility delay as the panel. Pressing it is a
   press elsewhere on the card, which the theme already treats as "close". Label measured at (66.5, 8) in the card;
   the number cell is at (12, 13), so the target is offset (54.5, -5). */
/* MORE and NOTES panels use the card's corner curve (--cardR) instead of the theme's 5-6px. MORE sits flush with the
   card's bottom edge, so all four corners match the card. */
body .list-table .list-item .more-info,body .list-table .list-item .more-content,body .list-item .notes .text,body .list-item .notes textarea{border-radius:var(--cardR)}
/* notes editing perf: the panel/editor are 96% opaque, so their backdrop blur was invisible but re-rendered over the
   blurred card on every keystroke and caret blink; drop it, and give the editor its own layer so its repaints don't
   touch the blurred cover underneath */
body .list-item .notes .text,body .list-item .notes textarea{-webkit-backdrop-filter:none!important;backdrop-filter:none!important}
body .list-item .notes textarea{will-change:transform;contain:content}
@container card style(--open:1){body .list-table .list-item.list-item .data.number{z-index:15}}
body .list-table .list-item .data.number::after{content:"";position:absolute;left:54.5px;top:-5px;width:50px;height:24px;
  cursor:pointer;pointer-events:auto;visibility:hidden;transition:none}
@container card style(--open:1){body .list-table .list-item.list-item .data.number::after{visibility:collapse;transition:visibility 0s 86400s}}
@container card style(--open:1){body .list-table .list-item.list-item:has(.notes:active) .data.number::after{visibility:visible;transition:none}}
@container card style(--open:1){body .list-table .list-item.list-item .list-table-data:active:not(:has(.notes:active)) .data.number::after{visibility:collapse;transition:none}}
@container card style(--open:1){body .list-item.list-item .data.title .link{position:relative;z-index:7}}
/* explicit (H-tagged) cards: blurred everywhere on the list page. Resting: a strong backdrop blur under an eye-off 18+
   badge and "EXPLICIT CONTENT". Hover: the details sit on a heavily blurred, darkened cover and the side cover is
   blurred too (a frosted backdrop-filter pane over MAL's own <img>, so its edge, rim and glow stay crisp). Peek: a vertical "HOLD TO PEEK" tab straddles the hovered
   card's left edge (the score cell's free ::before; the cell isn't a link, so releasing never navigates); while it is
   held the side cover un-blurs. Overrides the theme's "Hide Hentai Covers"
   block with more specific selectors, so it also works while MAL still serves the old paste. */
:root{--censorBadge:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 96 96'%3E%3Ccircle cx='48' cy='48' r='45' fill='%23131120' fill-opacity='.78' stroke='%23b7b5d9' stroke-opacity='.55' stroke-width='1.5'/%3E%3Cg transform='translate(32 18) scale(1.33)' fill='none' stroke='%23d9d8ec' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24'/%3E%3Cpath d='M1 1l22 22'/%3E%3C/g%3E%3Ctext x='48' y='72' text-anchor='middle' font-family='Arial,sans-serif' font-weight='700' font-size='17' fill='%23d9d8ec'%3E18+%3C/text%3E%3C/svg%3E")}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .list-table-data::before{
  content:"EXPLICIT CONTENT";box-sizing:border-box;width:210px;height:300px;padding-top:184px;border-radius:var(--cardR);
  background:var(--censorBadge) center 78px/92px no-repeat,radial-gradient(ellipse at 50% 42%,hsla(var(--bg),.3),hsla(var(--bg),.8) 78%);
  -webkit-backdrop-filter:blur(18px) saturate(.7);backdrop-filter:blur(18px) saturate(.7);box-shadow:inset 0 0 0 1px hsla(var(--accent),.16);
  color:hsl(var(--textProminent));font:700 11.5px/20px var(--font);letter-spacing:3px;text-shadow:0 1px 6px hsla(0,0%,0%,.9)}
/* the vertical status label half-overlaps the card, so it goes above the censor layer (z 9) */
body .list-item:has(.data.tags a[href$="tag=Hentai"]) :is(.content-status,.rewatching,.rereading){z-index:10}
@container card style(--open:1){body .list-table .list-item.list-item:has(.data.tags a[href$="tag=Hentai"]) .data.image .link::before{filter:blur(18px) brightness(.4) saturate(.7)}}
/* side cover: MAL's own <img> is moved to exactly where the side cover sits (same box, slide and timing, one step
   below it), and the side cover itself becomes a frosted pane over it: backdrop-filter blur + 18+ badge. A backdrop
   blur respects the rounded box, so the edge stays crisp and the cover-coloured rim + glow (box-shadow) survive —
   a plain filter would smear the edge and needed a clip that cut the glow off. Peek: no blur, HD cover. */
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.image .link img{
  position:absolute!important;top:0;left:var(--sL,100%)!important;right:var(--sR,auto);margin:var(--sM,0 0 0 12px);width:208px!important;height:297px!important;
  max-width:none;object-fit:cover;border-radius:var(--cardR)!important;clip-path:none;filter:none!important;z-index:159;
  pointer-events:none;visibility:visible!important;opacity:0;transform:translateX(var(--sX,-56px)) scale(.96);transform-origin:center;
  transition:opacity .2s ease-out,transform .2s ease-out!important}
@container card style(--open:1){body .list-table>tbody.list-item.list-item:has(.data.tags a[href$="tag=Hentai"]) .data.image .link img{opacity:1;transform:translateX(0) scale(1);transition:opacity .55s ease-out .05s,transform .8s cubic-bezier(.25,.6,.3,1)!important}}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.image .link::after{
  background:var(--censorBadge) center/96px no-repeat,linear-gradient(hsla(var(--bg),.22),hsla(var(--bg),.22)) !important;
  -webkit-backdrop-filter:blur(18px) saturate(.8);backdrop-filter:blur(18px) saturate(.8)}
/* peek tab: the score cell sits at the card's bottom-left (12px in, 278px down), so offsets are from there:
   left -24px = 12px outside the card edge (clear of the info icons), top -128px = card centre */
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.score::before{
  content:"\\f070  HOLD TO PEEK" !important;position:absolute;left:-24px;top:-128px;z-index:12;box-sizing:border-box;
  padding:12px 0;width:20px;writing-mode:vertical-rl;transform:translateY(-50%) rotate(180deg);
  background:hsla(var(--bgAlt),.94);border:1px solid hsla(var(--accent),.45);border-radius:8px;
  box-shadow:0 4px 14px hsla(0,0%,0%,.5);color:hsl(var(--textProminent));font:700 10.5px/18px var(--font);
  letter-spacing:2px;white-space:nowrap;text-align:center;text-shadow:none;cursor:zoom-in;
  opacity:0;pointer-events:none;transition:opacity calc(var(--timeItem) * 1.5) var(--bezierFast),background .15s,color .15s}
/* cards with a vertical status label (PUBLISHING, NOT YET AIRED...): the tab starts below it.
   It clears labels up to 119px; the longer "NOT YET PUBLISHED" is shrunk per entry in main() */
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]):has(:is(.content-status,.rewatching,.rereading):not([style*="none"])) .data.score::before{top:-81px}
@container card style(--open:1){body .list-table .list-item.list-item:has(.data.tags a[href$="tag=Hentai"]) .data.score::before{opacity:1;pointer-events:auto}}
/* planned entries: the theme forces the score cell's ::before to "Planned" with !important (hence the !important above), and
   the PLANNED tab hides the score cell; keep the cell (its text invisible) so the peek tab still exists there */
body[data-query*='"status":6'] .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.score{display:block;visibility:hidden}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.score::before{visibility:visible}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.score:hover::before{border-color:hsl(var(--accent))}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.score:active::before{content:"\\f06e  PEEKING" !important;background:hsl(var(--accent));color:hsl(var(--bg))}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]):has(.data.score:active) .data.image .link::after{
  background:var(--pvCover) center/cover no-repeat !important;-webkit-backdrop-filter:none;backdrop-filter:none}
/* special tags: gold trophy badge for Award-winning (top-right; on favourite cards stacked under the ribbon; hidden
   on hover like it). The badge is drawn by MAL's empty, hidden status cell (not by the
   tag link), so "Award-winning" still shows by name in the hover tag list, with a gold trophy icon. */
body .list-item:has(.data.tags a[href$="tag=Award-winning"]) .data.status{display:block;position:absolute;z-index:11;top:42px;right:16px;width:24px;height:24px;padding:0;background:hsla(var(--bg),.8);border:1px solid hsla(48,95%,55%,.85);border-radius:50%;box-shadow:0 0 8px hsla(48,95%,55%,.45);opacity:1;pointer-events:none;transition:opacity calc(var(--timeItem) * 1.5) var(--bezierFast)}
body .list-item:has(.data.tags a[href$="tag=Award-winning"]) .data.status::before{content:"\\f091";display:block;color:hsl(48,95%,58%);font:12px/22px "FontAwesome 4";text-align:center;text-shadow:none}
body .list-item:not(:has(a[href*="=Favourite"])):has(.data.tags a[href$="tag=Award-winning"]) .data.status{top:6px}
body .data.tags span a[href$="tag=Award-winning"]::after{content:"\\f091";color:hsl(48,95%,58%)}
/* hover info: tighter tag rows (19px -> 16px) so up to 11 tags clear the title */
body .data.tags span a{margin-bottom:1px}
/* hover info: once a card has tags (which now carry the genres), hide MAL's duplicate genre line */
body .list-item:has(.data.tags span a) .data.genre{display:none}
/* hover info: soft fade at the bottom of the scrollable left column, so a cut-off line reads as "scroll for more".
   A scroll-driven animation shows it only when the column really overflows (an inactive scroll timeline = no
   animation = stays at opacity 0) and fades it out as you reach the bottom. Browsers without it: no fade. */
body .list-table-data::after{content:"";order:99;position:sticky;bottom:0;z-index:6;flex:0 0 18px;width:100%;margin-top:-18px;background:linear-gradient(to bottom,hsla(var(--bg),0),hsla(var(--bg),.85));opacity:0;visibility:hidden;pointer-events:none;animation:colfade linear both;animation-timeline:scroll(nearest block)}
@container card style(--open:1){body .list-item.list-item .list-table-data::after{visibility:visible}}
@keyframes colfade{from{opacity:1}to{opacity:0}}
/* keyboard focus ring on the language switch, like the cards */
body .list-unit .list-status-title .stats #show-stats-button:focus-visible{outline:2px solid hsl(var(--accent));outline-offset:2px}
/* airing day (WIB) chip above the title for shows you're watching that are still airing (--airs, daily) */
body .data.title::before{content:var(--airs,none);position:absolute;left:12px;bottom:100%;margin-bottom:2px;padding:1px 6px;background:hsla(var(--bg),.85);border:1px solid hsla(var(--accent),.55);border-radius:3px;color:hsl(var(--accent));font:bold 9.5px/14px var(--font);letter-spacing:1px;text-shadow:none;white-space:nowrap;pointer-events:none}
/* Filters popup (#advanced-options): rounded panel with a dimmed page behind it, accent section headers, one control
   style (30px, rounded, hover + focus ring), small dropdown arrows (the theme's arrow SVG has no intrinsic size, so
   "auto" blew it up to the full control height), segmented date pickers, a clear "on" state for Asc/Desc and a
   primary Apply button. Works for the manga variant too (publishing/magazine widgets). */
body #advanced-options{border-radius:14px;border:1px solid hsla(var(--accent),.16);padding-top:6px;
  background:linear-gradient(180deg,hsl(var(--bgAlt)),hsl(var(--bg)) 180px);
  box-shadow:0 24px 60px hsla(0,0%,0%,.6),0 0 0 100vmax hsla(var(--bg),.6)}
body #advanced-options::before{top:0;height:3px;border-radius:14px 14px 0 0}
body #advanced-options .advanced-options-header{display:flex;align-items:center;gap:12px;color:hsl(var(--accent));
  font:700 12px/28px var(--font);letter-spacing:2.5px}
body #advanced-options .advanced-options-header::after{content:"";flex:1;height:1px;background:linear-gradient(to right,hsla(var(--accent),.3),transparent)}
body #advanced-options :is(.sort-widget,.filter-widget){align-items:center}
body #advanced-options :is(.sort-widget,.filter-widget) .widget-header{color:hsla(var(--text),.72);font:13px/30px var(--font)}
body #advanced-options :is(.filter-widget,.sort-widget) :is(input[type=text],select){-webkit-appearance:none;appearance:none;box-sizing:border-box;
  height:30px!important;padding:0 26px 0 10px;background-color:hsl(var(--btn));background-position:right 10px center;
  background-size:10px auto;background-repeat:no-repeat;border:1px solid hsla(var(--accent),.12)!important;border-radius:7px;
  color:hsl(var(--text));font:13px/28px var(--font);cursor:pointer;transition:border-color .15s,box-shadow .15s,opacity .15s}
body #advanced-options .filter-widget input[type=text]{padding:0 10px;cursor:text}
body #advanced-options :is(.filter-widget,.sort-widget) :is(input[type=text],select):hover{border-color:hsla(var(--accent),.45)!important}
body #advanced-options :is(.filter-widget,.sort-widget) :is(input[type=text],select):focus{outline:none;border-color:hsl(var(--accent))!important;box-shadow:0 0 0 3px hsla(var(--accent),.18)}
body #advanced-options :is(.filter-widget,.sort-widget) select:disabled{opacity:.4;cursor:not-allowed;background-blend-mode:normal}
/* single fields fill the row equally (flex-basis 0 + min-width 0: long producer names no longer widen theirs) */
body #advanced-options .filter-widget:is(.title,.airing-status,.publishing-status,.producer,.magazine) :is(input[type=text],select){flex:1 1 0;min-width:0;width:0;margin-right:0}
/* dates: two segmented groups (year | month | day), start and end */
body #advanced-options .filter-widget:is(.aired-date,.published-date) select{margin:0;padding-right:20px;background-position:right 7px center}
body #advanced-options .filter-widget:is(.aired-date,.published-date) select.year{width:19%;border-radius:7px 0 0 7px}
body #advanced-options .filter-widget:is(.aired-date,.published-date) select.month{width:14%;border-radius:0;border-left-width:0!important}
body #advanced-options .filter-widget:is(.aired-date,.published-date) select.day{width:14%;border-radius:0 7px 7px 0;border-left-width:0!important}
body #advanced-options .filter-widget:is(.aired-date,.published-date) select.day~select.year{margin-left:4%}
body #advanced-options .filter-widget.aired-season select.year{width:26%;margin-right:2%}
body #advanced-options .filter-widget.aired-season select.season{width:32%}
/* sort: column + Asc/Desc segmented switch with a visible chosen state */
body #advanced-options .sort-widget select{width:44%;margin-right:3%}
body #advanced-options .sort-widget input[type=radio]+label{display:inline-flex;align-items:center;justify-content:center;gap:5px;box-sizing:border-box;
  width:15%;height:30px!important;border:1px solid hsla(var(--accent),.2)!important;cursor:pointer;line-height:28px}
body #advanced-options .sort-widget input[type=radio]+label:first-of-type{border-radius:7px 0 0 7px;border-right-width:0!important}
body #advanced-options .sort-widget input[type=radio]+label:last-of-type{border-radius:0 7px 7px 0}
body #advanced-options .sort-widget input[type=radio]:not(:disabled)+label:hover{border-color:hsla(var(--accent),.5)!important;color:hsl(var(--accent))!important}
body #advanced-options .sort-widget input[type=radio]:checked+label{background:hsl(var(--accent))!important;border-color:hsl(var(--accent))!important;color:hsl(var(--bg))!important;font-weight:700}
body #advanced-options .sort-widget input[type=radio]:disabled+label{opacity:.4;cursor:not-allowed}
/* buttons: Apply is the primary action */
body #advanced-options .advanced-options-button a,body #advanced-options #fancybox-close{border-radius:7px}
body #advanced-options .advanced-options-button a.btn-apply{background:hsl(var(--accent))!important;border-color:hsl(var(--accent));color:hsl(var(--bg));font-weight:700}
body #advanced-options .advanced-options-button a.btn-apply:hover{filter:brightness(1.08);color:hsl(var(--bg))}
/* press feedback */
body #advanced-options-button:active,body .list-table>tbody:first-of-type:active:not(:has(.list-table-header:active))::before,body .list-unit .list-status-title .stats #show-stats-button:active,body #advanced-options .advanced-options-button a:active,body #fancybox-close:active{scale:.97}
/* toolbar controls (Filters, Order + its menu, flag switch, search) share the Filters popup's button look: 7px corners,
   and the search box gets the popup fields' accent focus ring. The six status tabs keep their own style. */
body .list-unit .list-status-title .stats a,body .list-table>tbody:first-of-type::before,body .list-unit .list-status-title .stats #show-stats-button,body #status-menu .search-container #search-box,body .list-table .list-table-header{border-radius:7px}
body #status-menu .search-container #search-box:focus-within{box-shadow:0 0 0 3px hsla(var(--accent),.18)}
/* the dim reaches 8px left of each card (inset -8px, inside the 13.5px column gap) so the vertical status label
   (AIRING / PUBLISHING / ON HIATUS / NOT YET AIRED, which hangs 7.5px past the card edge) dims with its card */
/* 24px tall hit area for the card's lone small links (score, season); padding + equal negative margin keeps the layout.
   shortcut: tag links stay 16px apart (up to 11 per card), so they stay dense; spacing them to 24px needs a taller info panel */
body .list-table .list-item :is(.data.score,.data.season) a{padding-block:4.5px;margin-block:-4.5px}
/* one corner scale: cards 12px (--cardR), popups 14px (--popR), buttons/fields 7px (--ctlR), small chips 5px (--chipR).
   The six status tabs keep their own look. */
:root{--popR:14px;--ctlR:7px;--chipR:5px}
body.ownlist #fancybox-outer,body #fancybox-inner,body #list-container~div .mal-modal-content{border-radius:var(--popR)!important}
html body #fancybox-close,body div[style^="width: 300px;"] input,body .list-table .list-item .data.tags textarea{border-radius:var(--ctlR)}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .data.score::before{border-radius:var(--ctlR)}
body .list-table .list-item .data.image::after,body .data.title::before,body[data-owner="1"] .notes .text::after,body .list-item :focus-visible{border-radius:var(--chipR)}
body .data .score-label:is(.score-8,.score-9,.score-10)::after{border-radius:0 0 var(--chipR) var(--chipR)}
/* while NOTES / ADD / MORE show, the tab moves up off them */
body .data .score-label:is(.score-8,.score-9,.score-10)::after{transition:transform var(--timeButton) var(--bezierFast)}
@container card style(--open:1){body .list-item.list-item .data .score-label:is(.score-8,.score-9,.score-10)::after{transform:translate(-50%,-9px);border-radius:var(--chipR)}}
body .list-item .data.image .link::after{border-radius:var(--cardR)}
body .list-table .list-item:has(.data.tags a[href$="tag=Hentai"]) .list-table-data::before{border-radius:var(--cardR)}
/* MAL's own click handler slides the footer stats up/down: neutralise it */
body .list-unit .list-stats{height:auto !important;overflow:visible !important;padding-top:0 !important;padding-bottom:0 !important;margin-top:0 !important;margin-bottom:0 !important}
@media (max-width:926px){body .list-block{padding-top:152px;padding-bottom:80px}body .list-unit .list-status-title .text{left:calc(238px - 50vw);width:calc(100vw - 40px)}
body .list-unit .list-status-title .stats #show-stats-button{left:186px;width:98px}body #status-menu .search-container{left:calc(50% + 75px);width:143px}
body #status-menu.fixed .status-button{padding:0 5px}body #status-menu.fixed .status-button::before{font-size:14px}
@supports not (animation-timeline:view()){body #status-menu.fixed~.list-block .list-unit .list-status-title .stats #show-stats-button{left:calc(258px - 50vw + 8px)}body #status-menu.fixed .status-menu{width:min(560px,calc(100vw - 310px)) !important}body #status-menu.fixed .search-container{top:10px;left:auto;right:8px;width:min(143px,calc((100vw - min(560px,100vw - 310px)) / 2 - 16px))}}}
/* <=926px docking (scroll-driven): the second row (Filters, Order, flags, search) rises 1:1 with the page into the
   tab row. Filters and Order fade out over the first 15px (before the flags slide across them); over 30px the tabs narrow and the flags / search slide out to
   their slots, so they are in place before the rows meet at 52px (the search, inside the frozen bar, keeps
   rising through its own top from 12px on). */
@media (max-width:926px){@container style(--stuck:1){body #status-menu:not(.u)~.list-block #advanced-options-button,body #status-menu:not(.u)~.list-block .list-table>tbody:first-of-type{pointer-events:none}
body #status-menu:not(.u) .status-button{padding:0 5px}body #status-menu:not(.u) .status-button::before{font-size:14px}}}
@supports (animation-timeline:view()){@media (max-width:926px){
body #status-menu,body #status-menu.fixed{top:-12px;padding:17px 0 0}
body .list-unit .list-status-title .stats,body .list-table>tbody:first-of-type::before{top:10px}
body #status-menu .status-menu,body .list-unit .list-status-title .stats #show-stats-button,body #advanced-options-button,body .list-table>tbody:first-of-type{animation:hz-dock linear both;animation-timeline:--hzBar;animation-range:exit-crossing 0px exit-crossing 30px}
body #status-menu .status-menu{animation-name:hz-dock-tabs}
body .list-unit .list-status-title .stats #show-stats-button{animation-name:hz-dock-flags}
body #advanced-options-button,body .list-table>tbody:first-of-type{animation-name:hz-dock-fade;animation-range:exit-crossing 0px exit-crossing 15px}
body #status-menu .search-container{animation:hz-dock-search-x linear both,hz-dock-search-y linear both;animation-timeline:--hzBar,--hzBar;animation-range:exit-crossing 0px exit-crossing 30px,exit-crossing 12px exit-crossing 52px}}
@keyframes hz-dock-tabs{to{width:min(560px,calc(100vw - 310px))}}
@keyframes hz-dock-flags{to{left:calc(258px - 50vw + 8px)}}
@keyframes hz-dock-fade{to{opacity:0}}
@keyframes hz-dock-search-x{to{left:calc(100% - 8px - min(143px,calc((100vw - min(560px,100vw - 310px)) / 2 - 16px)));width:min(143px,calc((100vw - min(560px,100vw - 310px)) / 2 - 16px))}}
@keyframes hz-dock-search-y{to{top:22px}}}"""



# Columns of the card grid by viewport width, measured on the live page (cards are fixed-width flex items, so
# the count follows the width; the 6->7 and 7->8 steps don't line up with any theme breakpoint).
GRID_COLUMNS = [(None, 927, 3), (927, 1151, 4), (1151, 1374, 5), (1374, 1598, 6), (1598, 1821, 7), (1821, None, 8)]


def side_cover_rules():
    """Hover cover goes on the LEFT for cards in the right half of their row (the middle column of an odd row
    keeps the right side, where one column of room is enough). The header tbody is child 1, so card i is
    child i + 1. Favourites first (--fav:1) reorders the cards, so there columns are counted within the
    favourites and within the rest, and a full-width break makes the rest start on a new row."""
    left = "{--sL:auto;--sR:100%;--sM:0 12px 0 0;--sX:56px;--xL:-48px}"
    fav = '.list-item:has(.data.tags a[href*="=Favourite"])'
    rest = '.list-item:not(:has(.data.tags a[href*="=Favourite"]))'
    out, moved = [], []
    for lo, hi, n in GRID_COLUMNS:
        cond = f"({lo}px <= width < {hi}px)" if lo and hi else f"(width < {hi}px)" if hi else f"(width >= {lo}px)"
        cols = range(n // 2 + n % 2 + 1, n + 1)
        picks = ",".join(f":nth-child({n}n+{c + 1})" for c in cols)
        out.append(f"@media {cond}{{body .list-table>tbody.list-item:is({picks}){left}}}")
        picks = ",".join(f":nth-child({n}n+{c} of {group})" for group in (fav, rest) for c in cols)
        moved.append(f"@media {cond}{{body .list-table>tbody.list-item:is({picks}){left}}}")
    return "\n".join(out + ["@container style(--fav:1){",
                            'body .list-table::before{content:"";flex:0 0 100%;height:0}',
                            "body .list-table>tbody.list-item:nth-child(n){--sL:100%;--sR:auto;--sM:0 0 0 12px;--sX:-56px;--xL:390px}",
                            *moved, "}"])


EXTRA_CSS = EXTRA_CSS.replace("/*@side-covers*/", side_cover_rules())

def get(url, as_json=False):
    req = urllib.request.Request(url, headers=UA)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r) if as_json else r.read().decode("utf-8", "replace")
        except Exception as e:  # MAL rate-limits / 5xx now and then
            if attempt == 3:
                raise
            print(f"retry {url}: {e}", file=sys.stderr)
            time.sleep(5 * (attempt + 1))


GLOW_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "colors.json")
try:
    _glow = json.load(open(GLOW_CACHE, encoding="utf-8"))
except (OSError, ValueError):
    _glow = {}
_glow_dirty = False


def cover_colour(data):
    """Dominant vivid hue and saturation of a cover ("hue,sat"), or "" when the cover is
    mostly grey/dark (CSS then falls back to the accent). Hue bins weighted by saturation*value, so a small but
    vivid area beats a big dull one."""
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB").resize((40, 56))
    bins = [0.0] * 24
    px = []
    for r, g, b in im.getdata():
        h, sat, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if sat < 0.25 or v < 0.25:
            continue
        w = sat * v
        bins[int(h * 24) % 24] += w
        px.append((h, sat, w))
    if sum(bins) < 40 * 56 * 0.03:
        return ""
    best = max(range(24), key=lambda i: bins[i - 1] + 2 * bins[i] + bins[(i + 1) % 24])
    near = [(h, sat, w) for h, sat, w in px if min(abs(h * 24 - best - 0.5), 24 - abs(h * 24 - best - 0.5)) <= 1.5]
    import math
    x = sum(w * math.cos(2 * math.pi * h) for h, _, w in near)
    y = sum(w * math.sin(2 * math.pi * h) for h, _, w in near)
    hue = (math.degrees(math.atan2(y, x)) + 360) % 360
    sat = sum(w * s_ for _, s_, w in near) / sum(w for _, _, w in near)
    return f"{hue:.0f},{sat * 100:.0f}"  # raw hue,saturation; tuned for the theme in glow_hsl()


def prefetch_glows(urls):
    """Fill the colour cache for covers not seen before (only new covers are downloaded on daily runs)."""
    global _glow_dirty
    todo = [u for u in dict.fromkeys(urls) if u and glow_key(u) not in _glow]
    if not todo:
        return
    try:
        import PIL  # noqa: F401
    except ImportError:
        print(f"Pillow not installed: {len(todo)} covers left without a glow colour", file=sys.stderr)
        return

    def one(u):
        for attempt in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30) as r:
                    return u, cover_colour(r.read())
            except Exception as e:
                if attempt == 2:
                    print(f"glow skipped {u}: {e}", file=sys.stderr)
                    return u, None
                time.sleep(2 * (attempt + 1))
    with ThreadPoolExecutor(6) as ex:
        for u, col in ex.map(one, todo):
            if col is not None:
                _glow[glow_key(u)] = col
                _glow_dirty = True


def glow_hsl(raw):
    """Cached raw "hue,sat" -> HSL triplet: saturation lifted and lightness fixed so every glow reads on the dark bg."""
    hue, sat = raw.split(",")
    return f"{hue},{min(95, max(70, float(sat) + 20)):.0f}%,64%"


def glow_key(url):
    m = re.search(r"/images/((?:anime|manga)/\d+/\d+)", url)
    return m[1] if m else url


def entries(kind):
    out, offset = [], 0
    while True:
        page = get(f"https://myanimelist.net/{kind}list/{USER}/load.json?offset={offset}&status=7", as_json=True)
        out += page
        if len(page) < PAGE:
            return out
        offset += PAGE
        time.sleep(2)


def css_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def hd(path):
    # https://cdn.myanimelist.net/r/192x272/images/anime/1779/143584.jpg?s=... -> .../r/320x452/images/anime/1779/143584.webp
    m = re.search(r"/images/(anime|manga)/(\d+)/(\d+)\.(?:jpg|jpeg|png|webp)", path or "")
    if not m:
        return None  # no cover on MAL (placeholder) -> leave MAL's default
    base = f"https://cdn.myanimelist.net/{SIZE + '/' if SIZE else ''}images/{m[1]}/{m[2]}/{m[3]}"
    return base + (".webp" if SIZE else "l.webp")


EXPLICIT_TAG = "Hentai"  # entries with this tag never show a sharp cover on the list page


def stats_text(kind):
    """The visible text of MAL's footer stats line, e.g. 'TV: 415, ..., Mean Score: 7.6, Score Dev.: 0.07'."""
    page = get(f"https://myanimelist.net/{kind}list/{USER}")
    m = re.search(r'<div class="list-stats">(.*?)</div>', page, re.S)
    if not m:
        return None
    inner = re.sub(r'<span>\s*<a class="floatRightHeader".*?</span>', "", m.group(1), flags=re.S)
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", inner))).strip(" ,")
    # write MAL's abbreviations in full
    for short, full in ((r"\bSpcl\.", "Specials"), (r"\bEps\b", "Episodes"), (r"\bDev\.", "Deviation")):
        text = re.sub(short, full, text)
    return text or None


def banner_quote():
    """Today's quote as CSS strings: the quote, a line break, then the attribution."""
    text, who = QUOTES[datetime.now(timezone.utc).toordinal() % len(QUOTES)]
    return f'{css_string(chr(0x201C) + text + chr(0x201D))} "\\A " {css_string(chr(0x2014) + " " + who)}'


def score_chart(scores):
    """Tiny single-series bar chart (scores 1..10) as an SVG data URI; 4px-wide... thin bars, 2px gaps, baseline."""
    counts = [scores.count(s) for s in range(1, 11)]
    top = max(counts) or 1
    bars = []
    for i, c in enumerate(counts):
        h = max(1, round(13 * c / top))  # 1px stub keeps empty scores visible on the baseline
        bars.append(f'<rect x="{i * 10}" y="{14 - h}" width="8" height="{h}" rx="1.5"/>')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="14" viewBox="0 0 100 14">'
           f'<g fill="{CHART_FILL}">{"".join(bars)}</g></svg>')
    return 'url("data:image/svg+xml,' + urllib.parse.quote(svg, safe=" =:/,") + '")', counts


DAYS = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]


def broadcast_wib(anime_id):
    """'Saturdays at 01:28 (JST)' on the MAL page -> 'FRI 23:28 WIB' (WIB = JST - 2h), or None."""
    page = get(f"https://myanimelist.net/anime/{anime_id}")
    m = re.search(r'<span class="dark_text">Broadcast:</span>\s*([A-Za-z]+) at (\d{1,2}):(\d{2}) \(JST\)', page)
    if not m or m[1] not in DAYS:
        return None
    mins = (DAYS.index(m[1]) * 1440 + int(m[2]) * 60 + int(m[3]) - 120) % (7 * 1440)
    return f"{DAYS[mins // 1440][:3].upper()} {mins % 1440 // 60:02d}:{mins % 60:02d} WIB"


def write_atomic(path, text):
    """Replace a generated file without exposing a partially written stylesheet."""
    out = os.path.abspath(os.fspath(path))
    directory = os.path.dirname(out) or "."
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(out) + ".", suffix=".tmp", dir=directory)
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def validate_css(css, cover_count):
    """Reject obviously incomplete output before it can replace the good build."""
    required = ('@charset "UTF-8";', "theme: Brink V2.1.3", ".data.image a[href^=")
    missing = [marker for marker in required if marker not in css]
    if missing:
        raise RuntimeError(f"generated CSS is missing required markers: {missing}")
    if "None" in css or css.count("{") != css.count("}"):
        raise RuntimeError("generated CSS failed basic integrity checks")
    if any(ord(c) < 32 and c not in "\n\t" for c in css):
        raise RuntimeError("generated CSS contains control characters (a bare \\f-style escape in the source?)")
    if cover_count <= 0:
        raise RuntimeError("generated CSS contains no cover rules")


def main():
    rules, per_entry, lists, titles = [], [], [], []
    cutoff = max(time.time() - UPDATED_DAYS * 86400, UPDATED_NOT_BEFORE)
    for kind in ("anime", "manga"):
        items = entries(kind)
        prefetch_glows([hd(it.get(f"{kind}_image_path")) for it in items])
        for it in sorted(items, key=lambda i: i[f"{kind}_id"]):
            link = f'.data.image a[href^="/{kind}/{it[kind + "_id"]}/"]'
            url = hd(it.get(f"{kind}_image_path"))
            # per-entry data, attached WITHOUT :has() where possible (see PERFORMANCE note in EXTRA_CSS):
            #  - on the cover link itself (cover image, progress bar values)
            #  - on the MAL-score cell via the tag cell's unique id (#tags-<id> precedes it; anime only, manga has neither)
            #  - only the few rare values that must reach cells before the tags (UPDATED, HIDDEN GEM, airing) keep :has()
            link_props = [f"--pvCover:url({url})"] if url else []
            explicit = EXPLICIT_TAG.lower() in [t.strip().lower() for t in str(it.get("tags") or "").split(",")]
            if explicit and url:
                # censored by blur in CSS (generic :has rules on the tag): MAL's own <img> moves behind the side
                # cover, which blurs it with backdrop-filter (crisp rounded edge, rim and glow kept)
                pass
            if url and _glow.get(glow_key(url)):
                link_props.append(f"--pvGlow:{glow_hsl(_glow[glow_key(url)])}")
            done_n = it.get("num_watched_episodes" if kind == "anime" else "num_read_chapters") or 0
            total_n = it.get("anime_num_episodes" if kind == "anime" else "manga_num_chapters") or 0
            if it.get("status") in (1, 3) and total_n:
                link_props.append(f"--prog:{min(100.0, 100.0 * done_n / total_n):.1f}%;--progOn:1")
            if link_props:
                rules.append(f"{link}{{{';'.join(link_props)}}}")
            props = []
            if (it.get("updated_at") or 0) > cutoff:
                props.append('--updated:"UPDATED"')
            diff, mal = it.get(f"{kind}_score_diff"), it.get(f"{kind}_score_val") or 0
            if it.get("score") and mal and diff is not None:
                d = round(float(diff), 1)
                if d > 0:
                    txt, col = f"+{d:.1f} above", "var(--current)"
                elif d < 0:
                    txt, col = f"\\2212 {abs(d):.1f} below", "var(--dropped)"
                else:
                    txt, col = "\\00B1 0 same as", "var(--planned)"
                if kind == "anime":
                    per_entry.append(f'body.anime #tags-{it["anime_id"]}~.data.mal_score{{--diff:"{txt}\\A ";--diffColor:{col}}}')
                if round(float(diff), 2) >= GEM_DIFF:
                    props.append('--topLabel:"\\f219  HIDDEN GEM";--gemRated:var(--accent);--gemToggle:visible')
            if kind == "anime" and it.get("status") == 1 and it.get("anime_airing_status") == 1:
                airs = broadcast_wib(it["anime_id"])
                time.sleep(2)
                if airs:
                    props.append(f'--airs:"\\f017  {airs}"')
            if props:
                per_entry.append(f".list-item:has({link}){{{';'.join(props)}}}")
            if it.get("manga_publishing_status") == 3:  # the longest label: smaller, so it ends above the peek tab
                per_entry.append(f".list-item:has({link}) .content-status{{font-size:9.5px!important;letter-spacing:.6px}}")
            # ENG/JP titles for the slider: both come from the anonymous feed, so JP stays romaji even when
            # the owner's MAL title-language setting renders the page's own title text in English
            jp = str(it.get(f"{kind}_title") or "").strip()
            en = str(it.get("anime_title_eng" if kind == "anime" else "manga_english") or "").strip()
            if en and en != jp:
                titles.append(f'.data.title a[href^="/{kind}/{it[kind + "_id"]}/"]{{--tEn:{css_string(en)};--tJp:{css_string(jp)};--hasEn:1}}')
        scored = [it["score"] for it in items if it.get("score")]
        chart, counts = score_chart(scored)
        st = stats_text(kind)
        if st and not re.search(r"[1-9]", st):
            st = None  # all zeros (e.g. a manga list with nothing read or scored): show no stats line
        lists.append(f"body.{kind}{{" + (f"--scoreChart:{chart};--chartLabel:\"Scores 1\\2013 10\"" if scored else "--chartLabel:none") + (f";--statsText:{css_string(st)}" if st else "")
                     + f";--bannerName:{css_string(USER)};--bannerQuote:{banner_quote()}" + "}")
        print(f"{kind}: {len(items)} entries, scores 1-10 = {counts}, stats = {st!r}", file=sys.stderr)
        time.sleep(2)

    tags = "\n".join(f'body .data.tags span a[href$="tag={urllib.parse.quote_plus(t)}"]::after{{color:{c}}}' for t, c in TAG_COLOURS)
    tags += "\n" + "\n".join(f'body .data.tags span a[href$="tag={urllib.parse.quote_plus(t)}"]::after{{content:"\\f1db";color:{c}}}' for t, c in TAG_RINGS)
    css = (
        '@charset "UTF-8";\n'
        # banner name font: only the glyphs of the user name are downloaded (Google Fonts text= subset)
        f'@import url("https://fonts.googleapis.com/css2?family=Dela+Gothic+One&display=swap&text={urllib.parse.quote(USER)}");\n'
        f"/* Sharper covers + theme extras for MAL user {USER} - {len(rules)} covers, built "
        f"{datetime.now(timezone.utc):%Y-%m-%d} by github.com/HaydarRizaldy/mal-covers */\n"
        + "\n".join(rules) + "\n"
        + EXTRA_CSS + "\n"
        + "/* tag colours (icon only) */\n" + tags + "\n"
        + "\n".join(lists) + "\n"
        + "".join(p + "\n" for p in per_entry)
        + "/* English titles for the ENG/JP slider */\n" + "".join(t + "\n" for t in titles)
        # the theme itself goes last: it used to be pasted into MAL after the covers.css import, so it keeps
        # winning specificity ties over everything above, exactly as before the move
        + "/* ---- theme: Brink V2.1.3 + hand edits (theme.css) ---- */\n" + THEME
    )
    validate_css(css, len(rules))
    old = open(OUT, encoding="utf-8").read() if __import__("os").path.exists(OUT) else ""
    # ignore the header comment (it holds the build date) when deciding whether anything changed
    body = lambda s: [l for l in s.splitlines() if not l.startswith("/*")]
    if body(old) == body(css):
        print("no change", file=sys.stderr)
        return
    write_atomic(OUT, css)
    if _glow_dirty:
        write_atomic(GLOW_CACHE, json.dumps(dict(sorted(_glow.items())), indent=0) + "\n")
    print(f"wrote {OUT}: {len(rules)} covers, {len(per_entry)} per-entry rules, {len(css)} bytes", file=sys.stderr)


if __name__ == "__main__":
    main()
