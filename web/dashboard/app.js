/* =================================================================
   HERMES PLAYS POKÉMON — Field Log client
   Vanilla JS, no framework. Binds to the pokemon-agent server's
   REST /state + WebSocket /ws contract:
     - WS event {type:"action", actions:[...], state_after:{...}}
     - WS event {type:"screenshot", data:{image:b64}}
     - WS event {type:"state_update", state:{...}}
     - WS event {type:"reasoning"|"decision"|"key_moment"|"alert", ...}
       (pushed by the agent via POST /event)
   Copied from NousResearch/pokemon-agent at f8a03e4 (MIT, see LICENSE),
   now pokeplay's own. web/live.py answers its REST routes from pokeplay's
   data. It has no /ws, so the field log polls /turns and the screen
   loops on /frame.png.
   ================================================================= */
(function () {
    'use strict';

    var BADGE_NAMES = ['Boulder','Cascade','Thunder','Rainbow','Soul','Marsh','Volcano','Earth'];
    var BADGE_INIT  = ['BLD','CSC','THD','RBW','SOU','MSH','VOL','ERT'];
    var TYPE_COLORS = {
        Normal:'#9a9577', Fire:'#c4412c', Water:'#4f7bd6', Grass:'#6f9b1e',
        Electric:'#c9a227', Ice:'#7fb6b6', Fighting:'#a33725', Poison:'#7e4a86',
        Ground:'#b89a4e', Flying:'#8779c4', Psychic:'#ad3f66', Bug:'#869520',
        Rock:'#72652f', Ghost:'#5a4878', Dragon:'#5838c4', Dark:'#4a3c34', Steel:'#8a8aa0'
    };
    function chipInk(hex){
        var c=[1,3,5].map(function(i){
            var v=parseInt(hex.slice(i,i+2),16)/255;
            return v<=0.04045?v/12.92:Math.pow((v+0.055)/1.055,2.4);
        });
        return (0.2126*c[0]+0.7152*c[1]+0.0722*c[2])>0.18?'#14130f':'#ffffff';
    }
    var POLL_MS = 2500, WS_BASE = 1000, WS_MAX = 20000;

    // --- state ---
    var ws=null, wsLive=false, wsDelay=WS_BASE, wsTimer=null, pollTimer=null;
    var autoScroll=true, turnCount=0, actionCount=0, lastStateJSON='', hasFrame=false;
    var sessionStart=Date.now();
    var milestonesRead=false;
    var seenMoments={}, gridMode=false, baseURL=loc(), replaying=false;
    var reports=Object.create(null), cardCount=0, currentCard=null, pendingCard=null, pendingTurn=null;
    var turnCursor=null;
    var CARD_CAP=80, LOOSE_CAP=80;
    var handOpen=false, pressing=false, handTab='pad', lastPaused=null;
    var memoryOpen=false, memoryTab='notes', memoryTimer=null, MEMORY_POLL_MS=5000, MEMORY_CAP=100;
    var requestOpen=false, requestSending=false;
    var HAND_LABEL={up:'▲',down:'▼',left:'◀',right:'▶',a:'A',b:'B',start:'START',select:'SELECT'};
    var HAND_KEYS=['up','down','left','right','a','b','start','select'], HAND_PRESS_CAP=30;
    var handCounts={up:0,down:0,left:0,right:0,a:0,b:0,start:0,select:0}, handTotal=0, handFailed=0, handLines=[];

    var $ = function(id){ return document.getElementById(id); };
    function loc(){ return window.location.protocol+'//'+window.location.host; }
    function wsurl(){ return (location.protocol==='https:'?'wss:':'ws:')+'//'+location.host+'/ws'; }
    function pad(n){ return n<10?'0'+n:''+n; }
    function clock(){ var d=new Date(); return pad(d.getHours())+':'+pad(d.getMinutes())+':'+pad(d.getSeconds()); }

    // ---- session timer ----
    setInterval(function(){
        var s=Math.floor((Date.now()-sessionStart)/1000);
        var h=Math.floor(s/3600), m=Math.floor((s%3600)/60), ss=s%60;
        $('metaSession').textContent = h+':'+pad(m)+':'+pad(ss);
    }, 1000);

    // ---- status ----
    function setStatus(live, text){
        var dot=$('statusDot');
        dot.className='status-dot '+(live?'live':'dead');
        $('statusText').textContent=text||(live?'live':'offline');
    }

    // ---- stuck meter ----
    function renderStuck(status){
        var stuck=(status&&status.stuck)||{};
        var alert=Number(stuck.alert)||3;
        var repeat=Number(stuck.repeat)||0;
        var swings=Number(stuck.oscillation)||0;
        var swingMax=2*alert;
        $('stuckRepeat').textContent=repeat+'/'+alert;
        $('stuckOscillation').textContent=swings+'/'+swingMax;
        $('stuckRepeatFill').style.width=Math.min(100,100*repeat/alert)+'%';
        $('stuckOscillationFill').style.width=Math.min(100,100*swings/swingMax)+'%';
        var hot=(repeat>=alert||swings>=alert);
        $('stuckRepeatFill').classList.toggle('alert',hot);
        $('stuckOscillationFill').classList.toggle('alert',hot);
    }
    function pollStatus(){
        fetch(baseURL+'/status',{cache:'no-store'}).then(function(r){ if(!r.ok) throw 0; return r.json(); })
        .then(function(s){
            renderStuck(s); renderPending(s); renderRequestLine(s);
            if(lastPaused===true&&s&&s.paused===false) flushHandPresses();
            if(s&&'paused' in s) lastPaused=s.paused;
        }).catch(function(){});
    }

    // ---- stream (the protagonist) ----
    function turnPlace(t){
        var name=String(t.map||'').replace(/^\d+-\d+-/,'').replace(/_/g,' ').replace(/([a-z0-9])([A-Z])/g,'$1 $2');
        var tile=Array.isArray(t.tile)&&t.tile.length?(' ('+t.tile.join(', ')+')'):'';
        return (name||'unknown place')+tile;
    }

    function trimLog(){
        var box=$('logContainer'), cards=box.querySelectorAll('.turn-card');
        while(cards.length>CARD_CAP){
            var old=cards[0];
            if(old===pendingCard){ pendingCard=null; pendingTurn=null; }
            delete reports[old.dataset.turn];
            old.remove();
            cards=box.querySelectorAll('.turn-card');
        }
        var loose=[];
        for(var i=0;i<box.children.length;i++) if(!box.children[i].classList.contains('turn-card')) loose.push(box.children[i]);
        while(loose.length>LOOSE_CAP){ loose[0].remove(); loose.shift(); }
    }

    function entry(kind, label, body, container){
        var box=container||currentCard||$('logContainer');
        var e=document.createElement('div');
        e.className='entry e-'+kind;
        var t=document.createElement('span'); t.className='e-time'; t.textContent=logTime||clock();  // pokeplay: logTime, the turn's own time
        var b=document.createElement('span'); b.className='e-body';
        if(label){ var l=document.createElement('span'); l.className='e-label'; l.textContent=label; b.appendChild(l); }
        b.appendChild(document.createTextNode(body));
        e.appendChild(t); e.appendChild(b); box.appendChild(e);
        trimLog();
        if(autoScroll) $('logContainer').scrollTop=$('logContainer').scrollHeight;
    }

    function newCard(extra){
        var card=document.createElement('section');
        card.className='turn-card'+(extra?' '+extra:'')+(cardCount%2?' alt':'');
        cardCount++;
        return card;
    }

    function makeTurnCard(t){
        var key=t.turn+'@'+t.time;
        var card=newCard('done');
        card.dataset.turn=key; card.dataset.turnNo=t.turn; card.dataset.time=t.time||'';
        card.dataset.hasReport=t.has_report?'1':'';
        var head=document.createElement('div'); head.className='turn-head';
        var no=document.createElement('span'); no.className='turn-no'; no.textContent='TURN '+t.turn;
        var when=document.createElement('span'); when.className='turn-time'; when.textContent=String(t.time||'').slice(11,19)||clock();
        var place=document.createElement('span'); place.className='turn-place'; place.textContent=turnPlace(t); place.title=place.textContent;
        var btn=document.createElement('button'); btn.type='button'; btn.className='report-btn'; btn.textContent='REPORT';
        btn.addEventListener('click', function(){ openReport(key); });
        head.appendChild(no); head.appendChild(when); head.appendChild(place); head.appendChild(btn);
        var body=document.createElement('div'); body.className='turn-body';
        card.appendChild(head); card.appendChild(body);
        $('logContainer').appendChild(card);
        trimLog();
        if(autoScroll) $('logContainer').scrollTop=$('logContainer').scrollHeight;
        return body;
    }

    function clearPending(){
        if(!pendingCard) return;
        pendingCard.remove(); pendingCard=null; pendingTurn=null;
    }

    function renderPending(status){
        if(!status||!status.busy||!('doing' in status)){ clearPending(); return; }
        var turn=status.turn;
        if(pendingCard&&pendingTurn!==turn) clearPending();
        if(!pendingCard){
            pendingCard=newCard('pending');
            pendingCard.dataset.turn='pending'; pendingCard.dataset.turnNo=turn;
            var head=document.createElement('div'); head.className='turn-head';
            var no=document.createElement('span'); no.className='turn-no'; no.textContent='TURN '+turn;
            var live=document.createElement('span'); live.className='turn-live'; live.textContent='IN FLIGHT';
            head.appendChild(no); head.appendChild(live);
            var body=document.createElement('div'); body.className='turn-body pending-body';
            pendingCard.appendChild(head); pendingCard.appendChild(body);
            $('logContainer').appendChild(pendingCard);
            pendingTurn=turn;
            trimLog();
            if(autoScroll) $('logContainer').scrollTop=$('logContainer').scrollHeight;
        }
        var text='thinking… '+Math.floor(status.busy_for||0)+' s';
        var doing=status.doing||{};
        if(doing.reply) text+='\n'+String(doing.reply).split('\n')[0];
        if(doing.action) text+='\n'+doing.action;
        pendingCard.querySelector('.pending-body').textContent=text;
    }

    function openReport(key){
        var parts=key.split('@'), label='TURN '+parts[0];
        $('reportTurn').textContent=label;
        $('reportBody').textContent='Loading report…';
        $('reportCopy').disabled=true;
        $('reportDrawer').classList.remove('hidden');
        $('reportBody').scrollTop=0;
        $('reportClose').focus();
        function show(text){
            if($('reportTurn').textContent!==label) return;
            $('reportBody').textContent=text;
            $('reportCopy').disabled=!text;
        }
        if(Object.prototype.hasOwnProperty.call(reports,key)){ show(reports[key]); return; }
        fetch(baseURL+'/report?turn='+encodeURIComponent(parts[0])+'&time='+encodeURIComponent(parts[1]||''),{cache:'no-store'})
        .then(function(r){ if(!r.ok) throw 0; return r.json(); })
        .then(function(d){ reports[key]=d.report||''; show(reports[key]); })
        .catch(function(){
            if($('reportTurn').textContent!==label) return;
            $('reportBody').textContent='No report saved for this turn.';
        });
    }
    function closeReport(){ $('reportDrawer').classList.add('hidden'); }
    function copyReport(){
        var text=$('reportBody').textContent;
        function fallback(){
            var ta=document.createElement('textarea'); ta.value=text; document.body.appendChild(ta); ta.select();
            try{ document.execCommand('copy'); }catch(e){}
            ta.remove();
        }
        if(navigator.clipboard&&navigator.clipboard.writeText) navigator.clipboard.writeText(text).catch(fallback);
        else fallback();
        var btn=$('reportCopy'); btn.textContent='COPIED'; setTimeout(function(){ btn.textContent='COPY'; },900);
    }

    function renderEvent(msg){
        var type=msg.type||msg.event||'status';
        var d=msg.data||msg;
        switch(type){
            case 'action': {
                var acts=msg.actions||d.actions||[];
                var txt=Array.isArray(acts)&&acts.length?acts.join(' · '):(d.action||'(idle)');
                entry('act','ACT', txt);
                turnCount++; actionCount+=Array.isArray(acts)?acts.length:1;
                $('metaTurn').textContent=turnCount; $('ctrActions').textContent=actionCount;
                break;
            }
            case 'reasoning': case 'thought': case 'think':
                entry('think','THINK', d.text||msg.text||''); break;
            case 'see':
                entry('see','SEE', d.text||msg.text||''); break;
            case 'decision':
                entry('decide','DECIDE', d.text||msg.text||''); break;
            case 'key_moment': case 'moment':
                addMoment(d.description||msg.description||'', d.category||'milestone', d.turn, false, d.time); break;
            case 'alert':
                entry('alert','ALERT', d.message||d.text||msg.message||''); break;
            case 'battle':
                entry('alert','BATTLE', 'vs '+(d.opponent||'???')+(d.result?' — '+d.result:'')); break;
            case 'state_update': case 'screenshot': break; /* silent */
            default:
                if(d.message||d.text||msg.message) entry('sys','', d.message||d.text||msg.message);
        }
    }

    // ---- screenshot ----
    function refreshGrid(){
        if(gridMode){
            $('gridMap').src = baseURL+'/screenshot/grid?scale=4&_t='+Date.now();
            if(!hasFrame){ hasFrame=true; }
            $('screenOverlay').classList.add('hidden');
        }
    }

    // ---- stats / readout ----
    function renderStats(state){
        if(!state) return;
        var p=state.player||{}, map=state.map||{};
        $('statMap').textContent = map.map_name||'—';
        var pos=p.position||{};
        $('statPosition').textContent='('+(pos.x!=null?pos.x:'—')+', '+(pos.y!=null?pos.y:'—')+')';
        $('statFacing').textContent = p.facing||'—';
        $('statMoney').textContent='₽'+(p.money!=null?Number(p.money).toLocaleString():'—');
        var pt=p.play_time;
        $('statPlayTime').textContent=(typeof pt==='string')?pt:'0:00:00';
        renderBadges(p.badge_count||0, p.badges||[]);
        renderTeam(state.party||[]);

        // battle
        var bt=state.battle;
        if(bt&&bt.in_battle){
            $('battleInfo').classList.remove('hidden');
            var foes=(bt.foes&&bt.foes.length)?bt.foes:[bt.enemy||{}];
            $('battleContent').textContent=(bt.type||'wild')+' · vs '+foes.map(function(en){
                return (en.species||'???')+' Lv.'+(en.level||'?');
            }).join(' & ');
        } else $('battleInfo').classList.add('hidden');

    }

    // ---- objectives (dynamic) ----
    var TIER_LABEL = { primary:'P', secondary:'S', tertiary:'T' };
    function renderObjectives(list){
        var ul=$('objectivesList'); ul.innerHTML='';
        if(!list.length){ var li=document.createElement('li'); li.className='obj-loading'; li.textContent='no objectives set'; ul.appendChild(li); return; }
        list.forEach(function(o){
            var li=document.createElement('li');
            li.className='obj obj-'+(o.tier||'tertiary')+(o.done?' done':'');
            var t=document.createElement('span'); t.className='obj-tier'; t.textContent=TIER_LABEL[o.tier]||'•';
            var x=document.createElement('span'); x.className='obj-text'; x.textContent=o.text||'';
            li.appendChild(t); li.appendChild(x); ul.appendChild(li);
        });
    }

    // ---- control (run state) ----
    function renderControl(state){
        $('ctrlState').textContent=state;
        $('btnStart').classList.toggle('active', state==='running');
        $('btnPause').classList.toggle('active', state==='paused');
        $('btnStop').classList.toggle('active', state==='stopped');
        $('btnStart').disabled = (state==='running');
        $('btnPause').disabled = (state!=='running');
        $('btnStop').disabled  = (state==='stopped');
    }
    function setControl(state){
        fetch(baseURL+'/control', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({state:state})})
            .then(function(r){ return r.json(); })
            .then(function(d){ if(d&&d.state) renderControl(d.state); })
            .catch(function(){});
    }

    // ---- game session ----
    function renderGame(active){
        var el=$('activeGame');
        if(!active){ el.textContent='no game loaded'; $('metaRun').textContent='—'; return; }
        var st=active.stats||{};
        el.innerHTML='';
        var name=document.createElement('span'); name.textContent=active.name||active.id;
        var sub=document.createElement('span'); sub.className='ag-sub';
        sub.textContent=(active.game||'red')+' · '+(st.turns||0)+' turns · brain '+(active.hermes_session_id?'linked':'pending');
        el.appendChild(name); el.appendChild(sub);
        $('metaRun').textContent='#'+(active.id||'').slice(-6);
    }
    function newGame(){
        // pokeplay: + NEW is SAVE; live.py saves a state under this name.
        var name=prompt('Save name (letters, digits, _ or -; blank: place and time):','');
        if(name===null) return; // cancelled
        fetch(baseURL+'/games/new',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:name||null})})
            .then(function(r){return r.json();})
            .then(function(d){ $('gameList').classList.add('hidden'); entry(d.error?'alert':'sys','', d.error?'Save failed: '+d.error:'Saved '+d.name+'.'); })
            .catch(function(){});
    }
    function toggleGameList(){
        var ul=$('gameList');
        if(!ul.classList.contains('hidden')){ ul.classList.add('hidden'); return; }
        fetch(baseURL+'/games').then(function(r){return r.json();}).then(function(d){
            ul.innerHTML='';
            (d.games||[]).forEach(function(g){
                var li=document.createElement('li');
                li.className='gl-item'+(g.id===d.active?' active':'');
                var n=document.createElement('span'); n.className='gl-name'; n.textContent=g.name||g.id;
                var m=document.createElement('span'); m.className='gl-meta';
                // pokeplay: a save has no turn or milestone counts; live.py sends meta.
                m.textContent=g.meta||((g.turns||0)+' turns · '+(g.save_count||0)+' saves · '+(g.milestones||0)+' milestones'+(g.latest_save?(' · '+g.latest_save):''));
                li.appendChild(n); li.appendChild(m);
                li.addEventListener('click', function(){ loadGame(g.id); ul.classList.add('hidden'); });
                ul.appendChild(li);
            });
            if(!(d.games||[]).length){ var e=document.createElement('li'); e.className='gl-meta'; e.textContent='no saved games yet'; ul.appendChild(e); }
            ul.classList.remove('hidden');
        }).catch(function(){});
    }
    function loadGame(id){
        // pokeplay: a load rewinds the model's progress and turn log too, so one click must not do it.
        if(!confirm('Load "'+id+'"? The game goes back to that moment, and so do the model\'s progress and turn log. Notes written since are dropped.')) return;
        entry('sys','','Loading '+id+' (waits for the turn in flight)…');
        fetch(baseURL+'/games/'+id+'/load',{method:'POST'}).then(function(r){return r.json();})
            .then(function(d){ entry(d.error?'alert':'sys','', d.error?'Load failed: '+d.error:'Loaded '+id+'.'); poll(); if(memoryOpen) loadMemories(); }).catch(function(){});
    }

    function renderBadges(count, list){
        var row=$('badgesRow'); row.innerHTML='';
        for(var i=0;i<8;i++){
            var has = (list&&list.length) ? list.indexOf(BADGE_NAMES[i])!==-1 : (typeof count==='number'&&i<count);
            var b=document.createElement('div');
            b.className='badge'+(has?' earned':''); b.title=BADGE_NAMES[i]+(has?' ✓':'');
            b.textContent=BADGE_INIT[i];
            row.appendChild(b);
        }
    }

    function renderTeam(party){
        var c=$('teamContainer'); c.innerHTML='';
        for(var i=0;i<6;i++){
            if(i<party.length) c.appendChild(pcard(party[i]));
            else { var e=document.createElement('div'); e.className='pcard empty';
                   var s=document.createElement('span'); s.className='pc-empty'; s.textContent='○';
                   e.appendChild(s); c.appendChild(e); }
        }
    }
    function pcard(m){
        var card=document.createElement('div'); card.className='pcard';
        var top=document.createElement('div'); top.className='pc-top';
        var nm=document.createElement('span'); nm.className='pc-name'; nm.textContent=m.nickname||m.species||'???';
        var lv=document.createElement('span'); lv.className='pc-lv'; lv.textContent='Lv'+(m.level||'?');
        top.appendChild(nm); top.appendChild(lv); card.appendChild(top);

        if(m.types&&m.types.length){
            var tw=document.createElement('div'); tw.className='pc-types';
            m.types.forEach(function(t){ var c2=document.createElement('span'); c2.className='type-chip';
                var color=TYPE_COLORS[t]||'#6b6b6b';
                c2.textContent=t; c2.style.background=color; c2.style.color=chipInk(color); tw.appendChild(c2); });
            card.appendChild(tw);
        }
        var hp=m.hp!=null?m.hp:0, mx=m.max_hp||1, pct=Math.max(0,Math.round(hp/mx*100));
        var hw=document.createElement('div'); hw.className='pc-hp';
        var bar=document.createElement('div'); bar.className='hpbar';
        var fill=document.createElement('div'); fill.className='hpfill'+(pct<=20?' low':pct<=50?' mid':'');
        fill.style.width=pct+'%'; bar.appendChild(fill);
        var txt=document.createElement('span'); txt.className='hp-text'; txt.textContent=hp+'/'+mx;
        hw.appendChild(bar); hw.appendChild(txt); card.appendChild(hw);

        if(m.status&&m.status!=='OK'){ var st=document.createElement('span'); st.className='pc-status'; st.textContent=m.status; card.appendChild(st); }
        if(m.moves&&m.moves.length){
            var mv=document.createElement('div'); mv.className='pc-moves';
            mv.textContent=m.moves.map(function(x){return (x&&typeof x==='object')?(x.name||'?'):x;}).join(' · ');
            card.appendChild(mv);
        }
        return card;
    }

    // ---- milestones ----
    function cardForMoment(atTurn, atTime){
        if(atTurn==null) return null;
        var cards=$('logContainer').querySelectorAll('.turn-card.done');
        var found=null;
        for(var i=0;i<cards.length;i++){
            if(Number(cards[i].dataset.turnNo)!==Number(atTurn)) continue;
            found=cards[i];
            if(atTime&&String(cards[i].dataset.time).slice(11,19)===String(atTime).slice(11,19)) return cards[i];
        }
        return found;
    }

    function addMoment(desc, category, atTurn, quiet, atTime){  // pokeplay: quiet, read back at page load, so not news
        if(!desc) return;
        var sig=category+'|'+desc;
        if(seenMoments[sig]) return;  // dedupe
        seenMoments[sig]=true;
        var tl=$('timeline');
        var empty=tl.querySelector('.tl-empty'); if(empty) empty.remove();
        var li=document.createElement('li'); li.className='tl-item';
        var dot=document.createElement('span'); dot.className='tl-dot '+(category||'milestone');
        var body=document.createElement('div'); body.className='tl-body';
        body.appendChild(document.createTextNode(desc));
        var turn=document.createElement('span'); turn.className='tl-turn'; turn.textContent=' · turn '+(atTurn!=null?atTurn:turnCount);
        body.appendChild(turn);
        li.appendChild(dot); li.appendChild(body);
        tl.insertBefore(li, tl.firstChild);
        var kind = category==='badge'?'moment':category==='alert'?'alert':'moment';
        if(!quiet) entry(kind, category==='alert'?'ALERT':'MILESTONE', desc, cardForMoment(atTurn, atTime));
        if(category==='badge'){ flashBadges(); }
    }
    function flashBadges(){
        var bs=$('badgesRow').querySelectorAll('.badge.earned');
        if(bs.length){ var last=bs[bs.length-1]; last.classList.add('flash'); setTimeout(function(){last.classList.remove('flash');},600); }
    }

    // ---- WebSocket ----
    function connect(){
        if(ws&&(ws.readyState===0||ws.readyState===1)) return;
        try{ ws=new WebSocket(wsurl()); }catch(e){ reconnect(); return; }
        ws.onopen=function(){ wsLive=true; wsDelay=WS_BASE; setStatus(true,'live (ws)'); entry('sys','','Connected to game server.'); };
        ws.onmessage=function(ev){ try{ handle(JSON.parse(ev.data)); }catch(e){} };
        ws.onclose=function(){ wsLive=false; setStatus(false,'reconnecting'); reconnect(); };
        ws.onerror=function(){};
    }
    function reconnect(){ if(wsTimer) return; wsTimer=setTimeout(function(){ wsTimer=null; connect(); }, wsDelay); wsDelay=Math.min(wsDelay*2, WS_MAX); }
    function handle(msg){
        var type=msg.type||msg.event;
        var payload=msg.data||msg.state||msg.state_after||null;
        if(type==='replay'&&Array.isArray(msg.events)){
            // Backfill the Field Log from the server's event buffer.
            replaying=true;
            msg.events.forEach(function(ev){ renderEvent(ev); });
            replaying=false;
            return;
        }
        if(type==='objectives'){ renderObjectives(msg.objectives||[]); return; }
        if(type==='control'){ renderControl(msg.state||'stopped'); return; }
        if(type==='game'){ renderGame(msg.active||null); return; }
        if(type==='action'){
            renderEvent(msg);
            if(msg.state_after){ var j=JSON.stringify(msg.state_after); if(j!==lastStateJSON){ lastStateJSON=j; renderStats(msg.state_after); } }
            refreshGrid();
        } else if(type==='state_update'&&payload){
            var j2=JSON.stringify(payload); if(j2!==lastStateJSON){ lastStateJSON=j2; renderStats(payload); }
            refreshGrid();
        } else if(type==='connected'){
            entry('sys','','Server online · v'+(msg.version||'?'));
        } else renderEvent(msg);
    }

    // ---- polling fallback ----
    function poll(){
        fetch(baseURL+'/state').then(function(r){ if(!r.ok) throw 0; return r.json(); })
        .then(function(s){ if(!wsLive) setStatus(true,'live (poll)');
            var j=JSON.stringify(s); if(j!==lastStateJSON){ lastStateJSON=j; renderStats(s); } refreshGrid(); })
        .catch(function(){ if(!wsLive) setStatus(false,'no signal'); });
    }

    // pokeplay: frames one after another; live.py holds each /frame.png until a new frame exists.
    // fetch() after "load", not img.src: image loads keep the page "loading" and Chrome's tab spinner on.
    // A canvas, not an img: Safari can paint an img blank while its new src loads, and the screen flickered.
    // The canvas is the frame's own size: scaling in drawImage blurred the art, so CSS does the scaling.
    function sleep(ms){ return new Promise(function(r){ setTimeout(r, ms); }); }
    async function streamScreen(){
        var canvas=$('gameScreen'), ctx=canvas.getContext('2d');
        for(;;){
            if(gridMode){ await sleep(500); continue; }
            try{
                var blob=await (await fetch(baseURL+'/frame.png',{cache:'no-store'})).blob();
                if(gridMode) continue;
                var bitmap=await createImageBitmap(blob);
                ctx.drawImage(bitmap, 0, 0); bitmap.close();
                if(!hasFrame){ hasFrame=true; $('screenOverlay').classList.add('hidden'); }
            }catch(e){ await sleep(1000); }
        }
    }

    // pokeplay: the field log is the run log (/turns); turns repeat after a load, so key them by time too.
    var seenTurns={}, logTime=null;
    function thought(reply){
        var see=/^[\s>*\-]*see\s*[:\-]\s*(.+)$/im.exec(reply||'');
        var think=/^[\s>*\-]*think\s*[:\-]\s*(.+)$/im.exec(reply||'');
        var lines=[];
        if(see) lines.push({kind:'see', text:see[1].trim()});
        if(think) lines.push({kind:'think', text:think[1].trim()});
        return lines.length?lines:[{kind:'think', text:(reply||'').trim()}];
    }
    function renderCounters(events){
        var blackouts=0, caught=0;
        events.forEach(function(e){
            if(e.kind==='blackout') blackouts++;
            else if(e.kind==='catch') caught++;
        });
        $('ctrBlackouts').textContent=blackouts;
        $('ctrCaught').textContent=caught;
        $('ctrBlackouts').parentNode.classList.toggle('alert', blackouts>0);
    }
    function pollMilestones(){
        fetch(baseURL+'/milestones',{cache:'no-store'}).then(function(r){ return r.json(); }).then(function(d){
            var events=(d&&d.milestones)||[];
            events.forEach(function(e){ addMoment(e.text, e.kind==='blackout'?'alert':e.kind, e.turn, !milestonesRead, e.time); });
            renderCounters(events);
            milestonesRead=true;
        }).catch(function(){});
    }
    function pollTurns(){
        var since=turnCursor?('?since='+encodeURIComponent(turnCursor)):'';
        fetch(baseURL+'/turns'+since,{cache:'no-store'}).then(function(r){ return r.json(); }).then(function(turns){
            turns.forEach(function(t){
                if(t.time&&(!turnCursor||t.time>turnCursor)) turnCursor=t.time;
                var key=t.turn+'@'+t.time;  // turn numbers repeat after a load
                if(seenTurns[key]) return;
                seenTurns[key]=true;
                clearPending();
                currentCard=makeTurnCard(t);
                logTime=(t.time||'').slice(11,19)||null;
                thought(t.reply).forEach(function(line){ renderEvent({type:line.kind, text:line.text}); });
                turnCount=t.turn-1;
                renderEvent({type:'action', actions:[t.action||'(no action)']});
                if(t.result) renderEvent({message:t.result});
                (t.notes||[]).forEach(function(n){ renderEvent({type:'alert', message:n}); });
                currentCard=null;
                logTime=null;
            });
        }).catch(function(){});
        pollMilestones();
        fetch(baseURL+'/objectives').then(function(r){return r.json();}).then(function(d){ renderObjectives((d&&d.objectives)||[]); }).catch(function(){});
        fetch(baseURL+'/control').then(function(r){return r.json();}).then(function(d){ renderControl((d&&d.state)||'stopped'); }).catch(function(){});
        fetch(baseURL+'/games/current').then(function(r){return r.json();}).then(function(d){ renderGame((d&&d.active)||null); }).catch(function(){});
    }

    // ---- hand control ----
    function setHand(open){
        if(open&&memoryOpen) setMemory(false);
        if(open&&requestOpen) setRequest(false);
        handOpen=open;
        $('handPanel').classList.toggle('hidden', !open);
        $('btnHand').classList.toggle('active', open);
        if(open) $('handStatus').textContent='ready · arrows and Z/X also work here';
    }
    function setHandTab(tab){
        handTab=tab;
        $('viewPad').classList.toggle('hidden', tab!=='pad');
        $('viewPresses').classList.toggle('hidden', tab!=='presses');
        $('tabPad').classList.toggle('active', tab==='pad');
        $('tabPresses').classList.toggle('active', tab==='presses');
    }
    function renderHandPresses(){
        var parts=[];
        HAND_KEYS.forEach(function(k){ if(handCounts[k]) parts.push(HAND_LABEL[k]+handCounts[k]); });
        $('pressCount').textContent=handTotal;
        $('pressTally').textContent=parts.length?parts.join('  '):'no presses yet';
        var ul=$('pressList'); ul.innerHTML='';
        handLines.forEach(function(line){
            var li=document.createElement('li'); if(line.failed) li.className='failed';
            var when=document.createElement('span'); when.textContent=line.time;
            var what=document.createElement('span');
            what.textContent=(line.failed?'! ':'')+HAND_LABEL[line.button]+(line.failed?' failed':'');
            li.appendChild(when); li.appendChild(what); ul.appendChild(li);
        });
    }
    function flushHandPresses(){
        if(!handTotal&&!handFailed) return;
        var parts=[];
        HAND_KEYS.forEach(function(k){ if(handCounts[k]) parts.push(HAND_LABEL[k]+handCounts[k]); });
        var text='Hand control while paused: '+(parts.length?parts.join(' '):'no successful presses');
        if(handFailed) text+=' · '+handFailed+' failed';
        entry('sys','',text+'.');
        handCounts={up:0,down:0,left:0,right:0,a:0,b:0,start:0,select:0};
        handTotal=0; handFailed=0; handLines=[];
        renderHandPresses();
    }
    function refreshControl(){
        return fetch(baseURL+'/control',{cache:'no-store'}).then(function(r){ return r.json(); })
            .then(function(d){ if(d&&d.state) renderControl(d.state); });
    }
    function pressHand(button){
        if(pressing) return;
        pressing=true;
        $('handStatus').textContent='waiting for the turn in flight…';
        fetch(baseURL+'/press',{method:'POST',headers:{'Content-Type':'application/json'},
                                body:JSON.stringify({button:button})})
        .then(function(r){
            if(!r.ok) return r.json().then(function(d){ throw new Error(d.error||('HTTP '+r.status)); });
            $('handStatus').textContent='pressed '+HAND_LABEL[button]+' · model paused';
            handCounts[button]++; handTotal++;
            handLines.unshift({time:clock(),button:button});
            if(handLines.length>HAND_PRESS_CAP) handLines.length=HAND_PRESS_CAP;
            renderHandPresses();
            return refreshControl();
        })
        .catch(function(e){
            $('handStatus').textContent='press failed';
            handFailed++;
            handLines.unshift({time:clock(),button:button,failed:true});
            if(handLines.length>HAND_PRESS_CAP) handLines.length=HAND_PRESS_CAP;
            renderHandPresses();
        })
        .finally(function(){ pressing=false; });
    }
    function handKey(e){
        if(!handOpen||e.repeat) return;
        if(!$('reportDrawer').classList.contains('hidden')) return;
        var target=e.target||{}, tag=(target.tagName||'').toLowerCase();
        if(tag==='input'||tag==='textarea'||target.isContentEditable) return;
        var map={ArrowUp:'up',ArrowDown:'down',ArrowLeft:'left',ArrowRight:'right',z:'a',x:'b',Z:'a',X:'b'};
        var button=map[e.key];
        if(!button) return;
        e.preventDefault();
        pressHand(button);
    }

    // ---- memory panel ----
    function setMemory(open){
        if(open&&handOpen) setHand(false);
        if(open&&requestOpen) setRequest(false);
        memoryOpen=open;
        $('memoryPanel').classList.toggle('hidden', !open);
        $('btnMemory').classList.toggle('active', open);
        if(memoryTimer){ clearInterval(memoryTimer); memoryTimer=null; }
        if(open){ loadMemories(); memoryTimer=setInterval(loadMemories, MEMORY_POLL_MS); }
    }
    function setMemoryTab(tab){
        memoryTab=tab;
        $('viewNotes').classList.toggle('hidden', tab!=='notes');
        $('viewDone').classList.toggle('hidden', tab!=='done');
        $('tabNotes').classList.toggle('active', tab==='notes');
        $('tabDone').classList.toggle('active', tab==='done');
    }
    function memoryEmpty(id, text){
        var ul=$(id); ul.innerHTML='';
        var li=document.createElement('li'); li.className='mem-empty'; li.textContent=text;
        ul.appendChild(li);
    }
    function memoryItem(item, isNote){
        var li=document.createElement('li'); li.className='mem-item';
        var text=document.createElement('span'); text.className='mem-text';
        text.textContent=isNote?(item.text||''):(item.title||'');
        var meta=document.createElement('span'); meta.className='mem-meta';
        var when=String(item.time||'').slice(11,19);
        meta.textContent='turn '+(item.turn!=null?item.turn:'—')+(when?' · '+when:'');
        li.appendChild(text); li.appendChild(meta);
        return li;
    }
    function renderMemoryList(id, list, isNote){
        var ul=$(id); ul.innerHTML='';
        var items=(list||[]).slice().reverse().slice(0,MEMORY_CAP);
        if(!items.length){ memoryEmpty(id, 'None yet.'); return; }
        items.forEach(function(item){ ul.appendChild(memoryItem(item, isNote)); });
    }
    function renderMemories(mem){
        $('noteCount').textContent=((mem&&mem.notes)||[]).length;
        $('doneCount').textContent=((mem&&mem.completed)||[]).length;
        renderMemoryList('notesList', mem&&mem.notes, true);
        renderMemoryList('doneList', mem&&mem.completed, false);
    }
    function loadMemories(){
        fetch(baseURL+'/memories',{cache:'no-store'}).then(function(r){ if(!r.ok) throw 0; return r.json(); })
        .then(function(mem){ if(memoryOpen) renderMemories(mem); })
        .catch(function(){
            if(!memoryOpen) return;
            $('noteCount').textContent='0'; $('doneCount').textContent='0';
            memoryEmpty('notesList', 'no memories file yet'); memoryEmpty('doneList', 'no memories file yet');
        });
    }

    // ---- request panel ----
    // Why separate from the status line: the one-second /status poll must not wipe a verdict or an error.
    function renderRequestLine(s){
        var text=(s&&s.request)||'';
        $('requestActive').classList.toggle('hidden', !text);
        if(!text) return;
        $('requestActiveText').textContent=text;
        var left=s.request_turns_left;
        $('requestTurnsLeft').textContent=(left==null)?'':String(left)+' turn'+(Number(left)===1?'':'s')+' left';
    }
    function requestMsg(text, isError){
        var m=$('requestMsg');
        m.textContent=text||'';
        m.classList.toggle('err', !!isError);
    }
    function refreshRequestStatus(){
        fetch(baseURL+'/status',{cache:'no-store'}).then(function(r){ if(!r.ok) throw 0; return r.json(); })
            .then(renderRequestLine).catch(function(){});
    }
    function setRequest(open){
        if(open&&handOpen) setHand(false);
        if(open&&memoryOpen) setMemory(false);
        requestOpen=open;
        $('requestPanel').classList.toggle('hidden', !open);
        $('btnRequest').classList.toggle('active', open);
        if(open) refreshRequestStatus();
    }
    function sendRequest(){
        if(requestSending) return;
        var input=$('requestText');
        var text=input.value.trim();
        if(!text){ requestMsg('Type a request first.', true); return; }
        requestSending=true; $('btnRequestSend').disabled=true;
        requestMsg('The referee is judging it (can take ~30 s)');
        fetch(baseURL+'/request',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:text})})
            .then(function(r){
                return r.json().catch(function(){ return {}; }).then(function(d){
                    if(!r.ok) throw new Error(d.error||('HTTP '+r.status));
                    return d;
                });
            })
            .then(function(d){
                var v=(d&&d.verdict)||null;
                if(v&&v.accepted===false){ requestMsg('Rejected: '+(v.reason||'no reason given'), true); return; }
                input.value='';
                requestMsg('Accepted: the model sees it from the next turn.');
            })
            .catch(function(e){ requestMsg('Request failed: '+((e&&e.message)||'no answer'), true); })
            .finally(function(){ requestSending=false; $('btnRequestSend').disabled=false; });
    }
    function clearRequest(){
        requestMsg('Clearing…');
        fetch(baseURL+'/clear',{method:'POST'})
            .then(function(r){
                return r.json().catch(function(){ return {}; }).then(function(d){
                    if(!r.ok) throw new Error(d.error||('HTTP '+r.status));
                    return d;
                });
            })
            .then(function(){ requestMsg('Request cleared.'); renderRequestLine(null); })
            .catch(function(e){ requestMsg('Clear failed: '+((e&&e.message)||'no answer'), true); });
    }

    // ---- toggles / init ----
    function initToggles(){
        $('togGame').addEventListener('click', function(){ gridMode=false; setTog(); poll(); });
        $('togGrid').addEventListener('click', function(){ gridMode=true; setTog(); refreshGrid(); });
        $('btnClearLog').addEventListener('click', function(){
            $('logContainer').innerHTML=''; reports=Object.create(null);
            pendingCard=null; pendingTurn=null; currentCard=null; closeReport();
        });
        $('reportClose').addEventListener('click', closeReport);
        $('reportCopy').addEventListener('click', copyReport);
        $('btnHand').addEventListener('click', function(){ setHand(!handOpen); });
        $('btnHandClose').addEventListener('click', function(){ setHand(false); });
        $('btnMemory').addEventListener('click', function(){ setMemory(!memoryOpen); });
        $('btnMemoryClose').addEventListener('click', function(){ setMemory(false); });
        $('btnRequest').addEventListener('click', function(){ setRequest(!requestOpen); });
        $('btnRequestClose').addEventListener('click', function(){ setRequest(false); });
        $('btnRequestSend').addEventListener('click', sendRequest);
        $('btnRequestClear').addEventListener('click', clearRequest);
        $('requestText').addEventListener('keydown', function(e){ if(e.key==='Enter'){ e.preventDefault(); sendRequest(); } });
        $('tabNotes').addEventListener('click', function(){ setMemoryTab('notes'); });
        $('tabDone').addEventListener('click', function(){ setMemoryTab('done'); });
        $('tabPad').addEventListener('click', function(){ setHandTab('pad'); });
        $('tabPresses').addEventListener('click', function(){ setHandTab('presses'); });
        renderHandPresses();
        var handButtons=document.querySelectorAll('.hand-pad button, .hand-system button');
        for(var i=0;i<handButtons.length;i++) handButtons[i].addEventListener('click', function(){ pressHand(this.dataset.button); });
        document.addEventListener('keydown', handKey);
        document.addEventListener('keydown', function(e){
            if(e.key!=='Escape') return;
            if(!$('reportDrawer').classList.contains('hidden')) closeReport();
            else if(requestOpen) setRequest(false);
            else if(handOpen) setHand(false);
            else if(memoryOpen) setMemory(false);
        });
        $('btnStart').addEventListener('click', function(){ setControl('running'); });
        $('btnPause').addEventListener('click', function(){ setControl('paused'); });
        $('btnStop').addEventListener('click', function(){ setControl('stopped'); });
        $('btnNewGame').addEventListener('click', newGame);
        $('btnGames').addEventListener('click', toggleGameList);
        var box=$('logContainer');
        box.addEventListener('scroll', function(){ autoScroll = box.scrollTop+box.clientHeight >= box.scrollHeight-30; });
    }
    function setTog(){
        $('togGame').classList.toggle('active', !gridMode);
        $('togGrid').classList.toggle('active', gridMode);
        $('gameScreen').classList.toggle('hidden', gridMode);
        $('gridMap').classList.toggle('hidden', !gridMode);
        if(gridMode) refreshGrid();
    }

    function init(){
        // pokeplay: no game-name fetch: live.py's / is the page, and index.html names LeafGreen, the one game played.
        fetch(baseURL+'/objectives').then(function(r){return r.json();}).then(function(d){ renderObjectives((d&&d.objectives)||[]); }).catch(function(){});
        fetch(baseURL+'/control').then(function(r){return r.json();}).then(function(d){ renderControl((d&&d.state)||'stopped'); }).catch(function(){});
        fetch(baseURL+'/games/current').then(function(r){return r.json();}).then(function(d){ renderGame((d&&d.active)||null); }).catch(function(){});
        initToggles();
        // pokeplay: no connect(): live.py has no /ws. The frame loop replaces its screenshot polling, and pollTurns the pushed events.
        poll(); pollTimer=setInterval(poll, POLL_MS);
        streamScreen();
        pollTurns(); setInterval(pollTurns, 2000);
        // The in-flight timer reads /status, so it cannot wait for the turn poll.
        pollStatus(); setInterval(pollStatus, 1000);
        setInterval(refreshGrid, 2000);
        setStatus(false,'connecting');
    }
    if(document.readyState==='loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
