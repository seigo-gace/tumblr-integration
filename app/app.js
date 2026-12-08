"use strict";
// Dashboard-first direct controls; the optional assistant has its own interaction scope.
// Same-origin /assistant only. Replies are text, never HTML.
(function init(){
  const aiMessages=document.getElementById("messages");
  const dashboardResults=document.getElementById("dashboard-results");
  let messages=dashboardResults;
  let aiOpen=false;
  const aiToggle=document.getElementById("ai-toggle");
  function setAiOpen(open){
    if(assistantBusy||sending||directBusy)return;
    aiOpen=open;
    document.getElementById("dashboard-tools").hidden=aiOpen||adminPage!=="operations";
    if(!aiOpen)cancelPatrolTimer();
    document.getElementById("chat-panel").hidden=!aiOpen;
    document.documentElement.classList.toggle("ai-open",aiOpen);
    aiToggle.setAttribute("aria-expanded",String(aiOpen));
    aiToggle.textContent=aiOpen?"AIを閉じる":"AI";
    document.getElementById("mobile-draw").hidden=aiOpen||adminPage!=="home"||!adminCampaign()||adminCampaign().state!=="open"||adminCampaign().accepting;
    document.getElementById("admin-search-box").hidden=true;
    messages=aiOpen?aiMessages:dashboardResults;
    document.getElementById("selected-title").textContent=aiOpen?"Tumblr AI Assistant":"TGtumbler 管理";
    if(aiOpen)scrollWorkspaceTo(document.getElementById("chat-panel"));
  }
  aiToggle.addEventListener("click",()=>setAiOpen(!aiOpen));
  const form=document.getElementById("chat-form");
  const instruction=document.getElementById("instruction");
  const connection=document.getElementById("connection");
  const oauthStatus=document.getElementById("oauth-status");
  const connect=document.getElementById("tumblr-connect");
  const toolsToggle=document.getElementById("tools-toggle");
  const toolsPanel=document.getElementById("owner-tools");
  function setTools(open){toolsPanel.classList.toggle("is-open",open);toolsToggle.setAttribute("aria-expanded",String(open));}
  toolsToggle.addEventListener("click",()=>setTools(!toolsPanel.classList.contains("is-open")));
  document.getElementById("tools-close").addEventListener("click",()=>{setTools(false);toolsToggle.focus();});
  const compactLayout=window.matchMedia("(max-width:1099px)");
  compactLayout.addEventListener("change",()=>setTools(false));
  document.addEventListener("keydown",event=>{if(event.key==="Escape"&&toolsPanel.classList.contains("is-open")){setTools(false);toolsToggle.focus();}});
  function revealTools(){setTools(true);}
  function closeMobileTools(){setTools(false);}
  document.getElementById("show-library").addEventListener("click",closeMobileTools);
  document.getElementById("show-drafts").addEventListener("click",revealTools);
  // Local, authenticated status only. It never probes or refreshes Tumblr.
  async function showOAuthStatus(){
    try{
      const response=await fetch("/oauth/status",{credentials:"same-origin"});
      if(!response.ok)throw new Error("oauth_status_unavailable");
      const state=await response.json();
      if(state.connected!==true){
        oauthStatus.textContent="Tumblr：未連携";
        connect.textContent="Tumblr連携";
        connect.title="本人のTumblrアカウントを連携";
        return;
      }
      if(state.can_publish!==true){
        oauthStatus.textContent="Tumblr：閲覧連携中。投稿権限の本人承諾が必要です";
        connect.textContent="投稿権限を追加";
        connect.title="Tumblr公式の認可画面で投稿権限を承諾";
        return;
      }
      connect.textContent="Tumblr再連携";
      connect.title="Tumblrの認可を更新";
      const expires=Number(state.expires_at);
      const expiry=Number.isFinite(expires)&&expires>0;
      if(expiry&&expires<=Date.now()/1000){
        oauthStatus.textContent="Tumblr：保存済み認可の期限経過（更新・再認可が必要な場合があります）";
      }else if(expiry&&expires<=Date.now()/1000+600){
        oauthStatus.textContent="Tumblr：認可の更新時期（実APIの権限は未検証）";
      }else{
        oauthStatus.textContent="Tumblr：連携情報保存済み（実APIの権限は未検証）";
      }
    }catch(error){
      oauthStatus.textContent="Tumblr：連携状態を確認できません";
    }
  }
  async function showOAuthSettings(){
    try{
      const response=await fetch("/oauth/status",{credentials:"same-origin"});
      if(!response.ok)throw new Error("status_unavailable");
      const result=await response.json();
      if(result.connected!==true){
        display("Tumblrの設定：アカウントは未連携です。OAuthクライアント設定："+(result.configured===true?"確認済み":result.configured===false?"不足または無効":"未確認"),"system");
        return;
      }
      const expiry=Number(result.expires_at);
      const expiryText=Number.isFinite(expiry)&&expiry>0
        ?new Date(expiry*1000).toLocaleString("ja-JP"):"期限情報なし";
      display("Tumblr設定（保存済み認可情報のみ）\n"+
        "OAuthクライアント設定："+(result.configured===true?"確認済み":result.configured===false?"不足または無効":"未確認")+"\n"+
        "対象ブログ："+String(result.blog||"未確認")+"\n"+
        "投稿権限："+(result.can_publish===true?"保存済み":"未確認／未承諾")+"\n"+
        "保存済み期限："+expiryText+"\n"+
        "公式APIの現在の権限確認や認証更新は実行していません。","system");
    }catch(error){
      display("Tumblr設定を読み出せません。保存済み情報は変更していません。","system");
    }
  }
  async function disconnectTumblr(){
    if(!window.confirm("このアプリに保存されたTumblr認可情報を解除しますか？予約投稿や取得操作が使えなくなります。Tumblr側の認可取り消しは別途必要です。"))return;
    try{
      const response=await fetch("/oauth/disconnect",{
        method:"POST",credentials:"same-origin",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify({confirmation:"disconnect_local_tumblr"})
      });
      if(!response.ok)throw new Error("oauth_disconnect_failed");
      const result=await response.json();
      if(result.connected!==false||result.local_credentials_removed!==true)
        throw new Error("oauth_disconnect_unverified");
      await showOAuthStatus();
      display("このアプリ内のTumblr連携情報を解除しました。Tumblr側の認可取消しは実行していません。","system");
    }catch(error){
      display("連携解除を確認できません。再送前に接続状態を確認してください。","system");
    }
  }
  showOAuthStatus();
  connect.addEventListener("click",async function(){
    connect.disabled=true;
    try{
      const response=await fetch("/oauth/start",{method:"POST",credentials:"same-origin"});
      if(!response.ok)throw new Error("oauth_not_ready");
      const data=await response.json();
      const url=new URL(data.authorize_url);
      if(url.protocol!=="https:"||url.hostname!=="www.tumblr.com"||url.pathname!=="/oauth2/authorize")
        throw new Error("invalid_oauth_redirect");
      window.location.assign(url.href);
    }catch(error){
      display("Tumblr連携を開始できません。運用ブログと認証設定を確認してください。","system");
      connect.disabled=false;
    }
  });

  // Library/Viewer is local-only. It never invokes a Tumblr endpoint.
  const libraryButton=document.getElementById("show-library");
  let libraryFilter="all";
  let libraryQuery="";
  let libraryOffset=0;
  const librarySelection=new Set();
  function libraryLink(url){
    try{
      const u=new URL(url);
      if(u.protocol!=="https:"||u.username||u.password)return null;
      const host=u.hostname.toLowerCase();
      if(host!=="tumblr.com"&&host!=="www.tumblr.com"&&!host.endsWith(".tumblr.com"))return null;
      return u.href;
    }catch(error){return null;}
  }
  function libraryMedia(url){
    try{
      const u=new URL(url);
      const host=u.hostname.toLowerCase();
      return u.protocol==="https:"&&!u.username&&!u.password&&
        (host==="media.tumblr.com"||host.endsWith(".media.tumblr.com"))?u.href:null;
    }catch(error){return null;}
  }
  async function libraryRequest(path,payload){
    const options={credentials:"same-origin"};
    if(payload){options.method="POST";options.headers={"Content-Type":"application/json"};options.body=JSON.stringify(payload);}
    const response=await fetch(path,options);
    if(!response.ok)throw new Error("library_http_"+response.status);
    return response.json();
  }
  async function libraryUpdate(ids,field,value){
    if(!ids.length)return;
    const result=await libraryRequest("/library/update",{candidate_ids:ids,field:field,value:value});
    if(result.verified!==true||result.updated!==ids.length)throw new Error("library_unverified");
  }
  let mediaHistoryQuery="";
  async function mediaHistory(offset=0,oldPanel=null,saved=null){
    try{
      const data=saved||await libraryRequest("/media/jobs?offset="+offset+"&limit=100"+
        (mediaHistoryQuery?"&candidate_id="+encodeURIComponent(mediaHistoryQuery):""));
      if(data.verified!==true||!Array.isArray(data.jobs)||
         !Number.isInteger(data.total)||data.offset!==offset||
         typeof data.has_next!=="boolean")throw new Error("history_unverified");
      const section=document.createElement("section");
      section.className="library-panel result-view";
      const title=document.createElement("h3");title.textContent="メディア保存履歴";
      section.appendChild(title);
      const searchControls=document.createElement("div");
      searchControls.className="library-controls";
      const candidateSearch=document.createElement("input");
      candidateSearch.type="search";candidateSearch.maxLength=100;
      candidateSearch.placeholder="候補IDで保存履歴を検索";
      candidateSearch.value=mediaHistoryQuery;
      candidateSearch.setAttribute("aria-label","保存済みメディアを候補IDで検索");
      const searchButton=document.createElement("button");
      searchButton.type="button";searchButton.textContent="探す";
      const applyFilter=function(){
        mediaHistoryQuery=candidateSearch.value.trim();mediaHistory(0,section);
      };
      searchButton.addEventListener("click",applyFilter);
      candidateSearch.addEventListener("keydown",function(e){
        if(e.key==="Enter"){e.preventDefault();applyFilter();}
      });
      searchControls.append(candidateSearch,searchButton);
      section.appendChild(searchControls);
      const counter=document.createElement("span");
      counter.textContent=(data.jobs.length?offset+1:0)+"～"+(offset+data.jobs.length)+
        " / "+data.total+"件";
      section.appendChild(counter);
      const capacityButton=document.createElement("button");
      capacityButton.type="button";capacityButton.textContent="保存容量を確認";
      capacityButton.addEventListener("click",async function(){
        capacityButton.disabled=true;
        try{
          const response=await fetch("/media/capacity",{credentials:"same-origin"});
          if(!response.ok)throw new Error("media_capacity_unavailable");
          const cap=await response.json();
          if(cap.verified!==true)throw new Error("media_capacity_unverified");
          const mib=function(bytes){return (bytes/1048576).toFixed(1)+"MiB";};
          display("メディア保存済み："+mib(cap.retained_bytes)+
            " / 上限 "+mib(cap.retained_limit_bytes)+
            "、保存先ディスク空き："+mib(cap.disk_free_bytes)+
            "、確保すべき空き："+mib(cap.minimum_free_bytes)+
            "。この表示だけでは次の保存成功を保証しません。","system");
        }catch(error){
          display("保存容量を確認できませんでした。保存操作は行っていません。","system");
        }finally{capacityButton.disabled=false;}
      });
      section.appendChild(capacityButton);
      for(const job of data.jobs){
        const line=document.createElement("div");line.className="library-controls";
        const text=document.createElement("span");
        text.textContent=job.candidate_id+" • "+job.state+
          (job.error_code?" • "+job.error_code:"")+
          (job.state==="completed"?" • "+job.output_bytes+"バイト":"");
        line.appendChild(text);
        if(job.state==="failed"&&/^[0-9a-f]{32}$/.test(job.id)&&typeof job.candidate_id==="string"&&
           Number.isInteger(job.media_index)&&job.media_index>=0){
          const retry=document.createElement("button");
          retry.type="button";retry.textContent="保存失敗を再試行";
          retry.addEventListener("click",async function(){
            if(!window.confirm("このメディアの保存・再取得について権利者の許可と利用規約上の許可を現在も確認済みですか？ 元の保存処理を1件だけ再実行します。"))return;
            retry.disabled=true;
            try{
              const result=await libraryRequest("/media/save",{
                candidate_id:job.candidate_id,media_index:job.media_index,
                rights_confirmed:true,retry_job_id:job.id
              });
              if(result.verified!==true)throw new Error("media_retry_unverified");
              display("メディア再保存の確認結果："+(result.state||result.job?.state||"確認済み"),"system");
              mediaHistory(offset,section);
            }catch(error){
              display("再保存を確認できませんでした。再送せず、履歴で結果を確認してください。","system");
            }finally{retry.disabled=false;}
          });
          line.appendChild(retry);
        }
        if(job.state==="completed"&&/^[0-9a-f]{32}$/.test(job.id)){
          const link=document.createElement("a");
          link.href="/media/file/"+job.id;link.textContent=(job.output_name||"").endsWith(".mp4")?"MP4を保存":"画像を保存";
          line.appendChild(link);
          const choose=document.createElement("button");
          choose.type="button";choose.textContent="修正案へ添付";
          choose.addEventListener("click",function(){
            if(sending||assistantBusy||saveDraft.disabled||pendingState){display("先の操作を完了または中断してから編集してください。入力は変更していません。","system");return;}
            if(!editingPublishedSourceId){display("先に下書き一覧から公開済み投稿の編集を選んでください。","system");return;}
            if(pendingRevisionJobs.some(item=>item.id===job.id)){display("このメディアは添付済みです。","system");return;}
            if(pendingRevisionJobs.length+pendingFiles.length>=5){display("添付は合計5件までです。","system");return;}
            pendingRevisionJobs.push({id:job.id,name:job.output_name||job.candidate_id});
            refreshAttachmentList();
          });
          if(editingPublishedSourceId)line.appendChild(choose);
        }
        section.appendChild(line);
      }
      if(!data.jobs.length){
        const note=document.createElement("p");
        note.textContent="保存履歴はまだありません。";
        section.appendChild(note);
      }
      const pager=document.createElement("div");pager.className="library-controls";
      const previous=document.createElement("button");
      previous.type="button";previous.textContent="前の100件";
      previous.disabled=offset===0;
      previous.addEventListener("click",function(){mediaHistory(Math.max(0,offset-100),section);});
      const next=document.createElement("button");
      next.type="button";next.textContent="次の100件";
      next.disabled=!data.has_next;
      next.addEventListener("click",function(){mediaHistory(offset+100,section);});
      const close=document.createElement("button");
      close.type="button";close.textContent="閉じる";
      close.addEventListener("click",function(){section.remove();});
      pager.append(previous,next,close);
      section.appendChild(pager);
      if(oldPanel)oldPanel.replaceWith(section);
      else messages.appendChild(section);
      messages.scrollTop=messages.scrollHeight;
    }catch(error){
      display("メディア保存履歴を取得できませんでした。表示中の履歴は保持しています。","system");
    }
  }
  // Reuse authenticated, single-job MediaSave. Never retry an uncertain result.
  let mediaSaving=false;
  function visibleMedia(item){
    const media=Array.isArray(item.media)?item.media:[];
    const indices=Array.isArray(item.media_display_indices)?item.media_display_indices:media.map((_,i)=>i);
    return Array.from(new Set(indices)).filter(i=>Number.isSafeInteger(i)&&i>=0&&i<media.length)
      .map(originalIndex=>({entry:media[originalIndex],originalIndex}))
      .filter(m=>m.entry&&["image","video"].includes(m.entry.type)&&libraryMedia(m.entry.url));
  }
  function mediaTargets(items){
    const out=[],seen=new Set();
    for(const item of items){
      if(!item||item.state!=="visible"||typeof item.candidate_id!=="string")continue;
      const media=Array.isArray(item.media)?item.media:[];
      const entries=visibleMedia(item).map(m=>({item,index:m.originalIndex,type:m.entry.type}));
      if(!media.length&&["video","video/mp4"].includes(item.type)&&libraryLink(item.url))
        entries.push({item,index:0,type:"video"});
      for(const ref of entries){
        const key=item.candidate_id+":"+ref.index;
        if(!seen.has(key)){seen.add(key);out.push(ref);}
      }
    }
    return out;
  }
  function appendSaveButtons(parent,item){
    const targets=mediaTargets([item]);
    for(const [position,ref] of targets.entries()){
      const save=document.createElement("button");save.type="button";
      save.textContent=(ref.type==="image"?"画像保存":"MP4保存")+(targets.length>1?" "+(position+1):"");
      save.addEventListener("click",()=>mediaSave(item,ref.index,save));parent.appendChild(save);
    }
    if(targets.length>1)appendBatchButton(parent,"投稿内すべて保存",async()=>targets);
  }
  async function selectedMediaItems(ids){
    const unique=Array.from(new Set(ids)),out=[];
    for(let i=0;i<unique.length;i+=50){
      const chunk=unique.slice(i,i+50);
      const data=await libraryRequest("/library/selected",{candidate_ids:chunk});
      if(data.verified!==true||!Array.isArray(data.items)||data.items.length!==chunk.length||
         data.items.some((item,j)=>item.candidate_id!==chunk[j]))throw new Error("selection_unverified");
      out.push(...data.items);
    }
    return out;
  }
  async function allFilteredItems(filter,query){
    let out=[],total=null;const ids=new Set();
    for(let offset=0;;offset+=100){
      const data=await libraryRequest("/library?filter="+encodeURIComponent(filter)+"&query="+encodeURIComponent(query)+"&offset="+offset+"&limit=100");
      if(data.verified!==true||!Array.isArray(data.items)||!Number.isInteger(data.total)||
         data.offset!==offset||(total!==null&&total!==data.total)||
         data.items.length!==Math.min(100,Math.max(0,data.total-offset)))throw new Error("library_changed");
      total=data.total;
      for(const item of data.items){
        if(ids.has(item.candidate_id))throw new Error("library_changed");
        ids.add(item.candidate_id);out.push(item);
      }
      if(out.length===total)return out;
    }
  }
  function appendBatchButton(parent,label,load){
    const button=document.createElement("button");button.type="button";button.textContent=label;
    button.addEventListener("click",async()=>{
      if(mediaSaving){display("別のメディア保存を処理中です。今回の保存はまだ開始していません。","system");return;}
      mediaSaving=true;button.disabled=true;
      try{await saveMediaBatch(await load());}
      catch(error){display("保存対象を確認できません。結果は保存履歴で確認してください。","system");}
      finally{mediaSaving=false;button.disabled=false;}
    });
    parent.appendChild(button);
  }
  async function saveMediaBatch(refs){
    if(!refs.length){display("保存可能な画像・動画がありません。","system");return;}
    const videos=refs.filter(x=>x.type==="video").length;
    if(!window.confirm("一括保存対象 "+refs.length+"件（動画 "+videos+"／画像 "+(refs.length-videos)+"）。すべてについて保存の権利・利用規約上の許可を確認済みですか？ 既存の容量・処理制限を守り、順次保存します。画面を開いたままにしてください。"))return;
    const section=document.createElement("section");section.className="result-view media-batch";
    const title=document.createElement("h3");title.textContent="一括保存";
    const progress=document.createElement("p");progress.setAttribute("role","status");
    const results=document.createElement("div");results.className="media-batch-results";
    section.append(title,progress,results);messages.appendChild(section);
    let done=0,failed=0,unknown=0,attempted=0;
    for(const ref of refs){
      progress.textContent="処理中 "+(attempted+1)+" / "+refs.length+"件";
      const line=document.createElement("div");
      line.textContent=(ref.item.title||ref.item.candidate_id)+" / "+(ref.index+1)+"：";
      results.appendChild(line);attempted++;
      try{
        const response=await fetch("/media/save",{method:"POST",credentials:"same-origin",
          headers:{"Content-Type":"application/json"},
          body:JSON.stringify({candidate_id:ref.item.candidate_id,media_index:ref.index,rights_confirmed:true})});
        const data=await response.json();
        if(!response.ok){
          const reason=typeof data.error==="string"&&/^[A-Z_]{1,80}$/.test(data.error)?data.error:"";
          if([400,409,422].includes(response.status)&&reason&&!["MEDIA_BUSY","MEDIA_JOB_IN_PROGRESS"].includes(reason)){
            failed++;line.append("保存失敗（"+reason+"）");
          }else{unknown++;line.append("結果未確認");}
          break;
        }
        const job=data.job||data,ident=job.id||job.job_id;
        if(data.verified!==true||job.state!=="completed"||!(/^[0-9a-f]{32}$/.test(ident||"")))throw new Error("unverified");
        const link=document.createElement("a");link.href="/media/file/"+ident;
        link.textContent=data.from_cache===true?"保存済みファイルを取得":"保存完了・ファイルを取得";
        line.appendChild(link);done++;
      }catch(error){unknown++;line.append("結果未確認・自動再送なし");break;}
    }
    progress.textContent="全"+refs.length+"件：保存確認 "+done+"件／失敗 "+failed+"件／結果未確認 "+unknown+"件／未実行 "+(refs.length-attempted)+"件";
    const history=document.createElement("button");history.type="button";history.textContent="保存履歴を確認";
    history.addEventListener("click",()=>mediaHistory(0));section.appendChild(history);
    if(attempted<refs.length){
      const rest=refs.slice(attempted);
      appendBatchButton(section,"未実行 "+rest.length+"件を保存",async()=>rest);
    }
    messages.scrollTop=messages.scrollHeight;
  }
  async function mediaSave(item,index,button){
    const selected=(item.media||[])[index];
    const direct=selected&&selected.type==="video"&&libraryMedia(selected.url);
    const directImage=selected&&selected.type==="image"&&libraryMedia(selected.url);
    const postFallback=index===0&&["video","video/mp4"].includes(item.type)&&!(item.media||[]).length&&libraryLink(item.url);
    if(mediaSaving||(!direct&&!postFallback&&!directImage))return;
    const kind=directImage?"画像":"MP4";
    if(!window.confirm("この"+kind+"の保存について、あなたが権利を持つか、権利者の許諾と利用規約上の保存許可を確認済みですか？ 未確認ならキャンセルしてください。Tumblr本番の投稿操作はしません。"))return;
    mediaSaving=true;button.disabled=true;
    const old=button.textContent;
    button.textContent="確認・変換中";
    try{
      const data=await libraryRequest("/media/save",{
        candidate_id:item.candidate_id,media_index:index,rights_confirmed:true
      });
      const job=data.job||data,ident=job.id||job.job_id;
      if(data.verified!==true||job.state!=="completed"||!(/^[0-9a-f]{32}$/.test(ident||"")))throw new Error("save_unverified");
      display(kind+"：保存先サーバーでファイル確認済み。","system");
      const link=document.createElement("a");link.href="/media/file/"+ident;link.textContent="保存済みファイルを取得";
      messages.appendChild(link);messages.scrollTop=messages.scrollHeight;
    }catch(error){
      display(kind+"保存できませんでした。権限・動画形式・空き容量・処理上限を確認してください。保存履歴に成否を記録しています。","system");
    }finally{mediaSaving=false;button.disabled=false;button.textContent=old;}
  }
  async function libraryView(item,index){
    if(!item||!Array.isArray(item.media)||!item.media.length)return;
    const media=visibleMedia(item);
    if(!media.length)return;
    const section=document.createElement("section");section.className="library-viewer";
    const heading=document.createElement("h3");heading.textContent=item.title||"投稿のメディア";
    const body=document.createElement("div");body.className="library-viewer-media";
    const toolbar=document.createElement("div");toolbar.className="library-viewer-tools";
    let cursor=Math.max(0,media.findIndex(function(m){return m.originalIndex===(index||0);}));
    async function render(){
      body.replaceChildren();
      const entry=media[cursor].entry;
      const source=libraryMedia(entry.url);
      if(entry.type==="image"){
        const img=document.createElement("img");img.src=source;img.alt="投稿内の画像";img.loading="lazy";
        img.referrerPolicy="no-referrer";body.appendChild(img);
      }else{
        const video=document.createElement("video");
        video.controls=true;video.preload="none";video.src=source;
        video.setAttribute("playsinline","");video.referrerPolicy="no-referrer";
        video.style.maxWidth="100%";video.style.maxHeight="65vh";
        body.appendChild(video);
        const a=document.createElement("a");a.href=source;a.target="_blank";a.rel="noopener noreferrer";
        a.textContent="動画の参照元を開く";body.appendChild(a);
      }
      save.hidden=entry.type!=="video"&&entry.type!=="image";
      save.textContent=entry.type==="image"?"画像保存":"MP4保存";
      position.textContent=(cursor+1)+" / "+media.length;
      try{
        const saved=await libraryRequest("/library/progress",{candidate_id:item.candidate_id,media_index:media[cursor].originalIndex});
        if(saved.verified!==true)throw new Error("not_saved");
      }catch(error){display("閲覧位置を保存できませんでした。","system");}
    }
    const prev=document.createElement("button");prev.type="button";prev.textContent="前へ";
    const next=document.createElement("button");next.type="button";next.textContent="次へ";
    const position=document.createElement("span");
    const close=document.createElement("button");close.type="button";close.textContent="閉じる";
    prev.addEventListener("click",function(){cursor=(cursor+media.length-1)%media.length;render();});
    next.addEventListener("click",function(){cursor=(cursor+1)%media.length;render();});
    close.addEventListener("click",function(){section.remove();});
    const save=document.createElement("button");save.type="button";save.textContent="MP4保存";
    save.addEventListener("click",function(){mediaSave(item,media[cursor].originalIndex,save);});
    prev.disabled=next.disabled=media.length<=1;
    toolbar.append(prev,position,next,save,close);
    if(mediaTargets([item]).length>1)appendBatchButton(toolbar,"投稿内すべて保存",async()=>mediaTargets([item]));
    section.append(heading,body,toolbar);
    messages.appendChild(section);messages.scrollTop=messages.scrollHeight;
    await render();
  }
  const followSelection=new Set();
  const followScopes=new WeakMap();
  let activeFollowSelection=followSelection;
  const followName=value=>typeof value==="string"&&/^[a-z0-9][a-z0-9-]{0,62}$/.test(value);
  function updateFollowSelection(){
    document.querySelectorAll(".follow-choice input").forEach(input=>{
      input.checked=(followScopes.get(input)||followSelection).has(input.value);
    });
    document.querySelectorAll(".follow-selection").forEach(bar=>{
      const selection=followScopes.get(bar)||followSelection;
      const count=bar.querySelector(".follow-count"),run=bar.querySelector(".bulk-follow");
      if(count)count.textContent=selection.size+"ブログ選択中（最大50件）";
      if(run)run.disabled=selection.size===0;
    });
  }
  function removeFollowTarget(blog){
    followSelection.delete(blog);activeFollowSelection.delete(blog);
    document.querySelectorAll('.follow-selection').forEach(bar=>followScopes.get(bar)?.delete(blog));
    updateFollowSelection();
  }
  function followChoice(blog,selection=followSelection){
    const label=document.createElement("label");label.className="follow-choice";
    const input=document.createElement("input");input.type="checkbox";input.value=blog;
    input.setAttribute("aria-label",blog+"を一括フォロー対象に選択");
    followScopes.set(input,selection);
    input.checked=selection.has(blog);
    input.addEventListener("change",()=>{
      activeFollowSelection=selection;
      if(input.checked){
        if(selection.size>=50&&!selection.has(blog)){
          display("一度に選択できるフォロー対象は50ブログです。現在の選択を実行または解除してください。","system");
        }else selection.add(blog);
      }else selection.delete(blog);
      updateFollowSelection();
    });
    label.append(input,document.createTextNode("選択"));return label;
  }
  function followControls(parent,visibleBlogs,selection=followSelection){
    const bar=document.createElement("div");bar.className="follow-selection";followScopes.set(bar,selection);
    const count=document.createElement("span");count.className="follow-count";count.setAttribute("role","status");
    const select=document.createElement("button");select.type="button";select.textContent="表示中を全選択";
    select.addEventListener("click",()=>{
      activeFollowSelection=selection;
      const names=[...new Set(visibleBlogs().filter(followName))];
      const extra=names.filter(name=>!selection.has(name));
      if(selection.size+extra.length>50){
        display("選択が50ブログを超えます。現在の選択を解除するか、対象を個別に選んでください。","system");return;
      }
      names.forEach(name=>selection.add(name));updateFollowSelection();
    });
    const clear=document.createElement("button");clear.type="button";clear.textContent="選択解除";
    clear.addEventListener("click",()=>{activeFollowSelection=selection;selection.clear();updateFollowSelection();});
    const run=document.createElement("button");run.type="button";run.className="bulk-follow";run.textContent="選択したブログを一括フォロー";
    run.addEventListener("click",()=>{
      activeFollowSelection=selection;
      if(!selection.size)return;
      const names=[...selection];
      post({message:"一括フォロー\n"+names.join("\n")},false,true);
    });
    count.textContent=selection.size+"ブログ選択中（最大50件）";run.disabled=!selection.size;
    bar.append(count,select,clear,run);parent.appendChild(bar);
  }
  async function showFollowCandidates(offset=0,oldPanel=null,saved=null){
    try{
      if(!saved){
        const response=await fetch("/discovery/candidates?blog_offset="+offset+"&blog_limit=50",{credentials:"same-origin"});
        if(!response.ok)throw new Error("discovery_unavailable");
        saved=await response.json();
        if(saved.verified!==true)throw new Error("discovery_unverified");
      }
      if(!Array.isArray(saved.blogs)||!Number.isSafeInteger(saved.total)||saved.total<0||
         saved.offset!==offset||saved.limit!==50)throw new Error("discovery_unverified");
      const panel=document.createElement("section");
      panel.className="library-panel result-view";
      const title=document.createElement("h3");
      title.textContent="保存済みのブログ候補（フォロー未実施）";
      panel.appendChild(title);
      const progress=document.createElement("p");
      progress.textContent="全"+saved.total+"件 / "+(saved.blogs.length?offset+1:0)+"～"+Math.min(offset+saved.blogs.length,saved.total)+"件";
      panel.appendChild(progress);
      if(saved.blogs.length)followControls(panel,()=>saved.blogs.map(b=>b.name));
      if(!saved.blogs.length){
        const line=document.createElement("p");
        line.textContent="保存済みのブログ候補がありません。まず巡回で探してください。";
        panel.appendChild(line);
      }
      saved.blogs.forEach(function(blog){
        if(!blog||!followName(blog.name))return;
        const row=document.createElement("div");row.className="library-controls";
        const label=document.createElement("span");label.textContent=blog.name;
        const propose=document.createElement("button");
        propose.type="button";propose.textContent="フォロー";
        propose.addEventListener("click",function(){
          propose.disabled=true;
          post({message:blog.name+"をフォローして"},false,true)
            .finally(function(){propose.disabled=false;});
        });
        row.append(followChoice(blog.name),label,propose);panel.appendChild(row);
      });
      const pager=document.createElement("div");pager.className="library-controls";
      const previous=document.createElement("button");previous.type="button";previous.textContent="前へ";
      previous.disabled=offset===0;
      previous.addEventListener("click",function(){showFollowCandidates(Math.max(0,offset-50),panel);});
      const next=document.createElement("button");next.type="button";next.textContent="次へ";
      next.disabled=offset+saved.blogs.length>=saved.total||!saved.blogs.length;
      next.addEventListener("click",function(){showFollowCandidates(offset+50,panel);});
      const close=document.createElement("button");close.type="button";close.textContent="閉じる";
      close.addEventListener("click",function(){panel.remove();});
      pager.append(previous,next,close);panel.appendChild(pager);
      if(oldPanel)oldPanel.replaceWith(panel);else messages.appendChild(panel);
      messages.scrollTop=messages.scrollHeight;
    }catch(error){
      display("フォロー候補を読み込めませんでした。フォロー操作は実行していません。","system");
    }
  }
  async function showExcludedBlogs(){
    try{
      const response=await fetch("/discovery/excluded",{credentials:"same-origin"});
      if(!response.ok)throw new Error("discovery_list_unavailable");
      const result=await response.json();
      if(!Array.isArray(result.blogs))throw new Error("discovery_list_invalid");
      const panel=document.createElement("section");
      panel.className="library-panel result-view";
      const heading=document.createElement("h3");
      heading.textContent="発見候補から除外したブログ";
      panel.appendChild(heading);
      if(!result.blogs.length){
        const empty=document.createElement("p");
        empty.textContent="除外中のブログはありません。";
        panel.appendChild(empty);
      }
      result.blogs.forEach(function(blog){
        const row=document.createElement("div");
        row.className="library-controls";
        const label=document.createElement("span");
        label.textContent=blog;
        const restore=document.createElement("button");
        restore.type="button";restore.textContent="候補へ戻す";
        restore.addEventListener("click",async function(){
          if(!window.confirm(blog+"を発見候補へ戻しますか？保存済みの古い投稿は自動復活しません。"))return;
          restore.disabled=true;
          try{
            const response=await fetch("/discovery/include",{
              method:"POST",credentials:"same-origin",
              headers:{"Content-Type":"application/json"},
              body:JSON.stringify({blog:blog})
            });
            if(!response.ok)throw new Error("discovery_include_failed");
            const receipt=await response.json();
            if(receipt.included!==true||receipt.refresh_required!==true)
              throw new Error("discovery_include_unverified");
            row.remove();
            display(blog+"を候補対象へ戻しました。投稿は公式APIで改めて取得・確認してください。","system");
          }catch(error){
            restore.disabled=false;
            display(blog+"の再登録を確認できません。操作状況を照合してください。","system");
          }
        });
        row.append(label,restore);
        panel.appendChild(row);
      });
      messages.appendChild(panel);
      messages.scrollTop=messages.scrollHeight;
    }catch(error){
      display("除外ブログ一覧を取得できません。保存済み設定は変更していません。","system");
    }
  }
  async function showLibrary(saved=null){
    let data;
    try{
      data=saved||await libraryRequest("/library?filter="+encodeURIComponent(libraryFilter)+"&query="+encodeURIComponent(libraryQuery)+"&offset="+libraryOffset+"&limit=50");
      if(data.verified!==true||!Array.isArray(data.items))throw new Error("not_verified");
    }catch(error){display("ライブラリを読み込めませんでした。保存状態を変更していません。","system");return;}
    const section=document.createElement("section");section.className="library-panel result-view";
    const heading=document.createElement("h3");heading.textContent="ライブラリ（保存候補）";
    const controls=document.createElement("div");controls.className="library-controls";
    const filter=document.createElement("select");filter.setAttribute("aria-label","ライブラリ絞り込み");
    for(const [value,label] of [["all","すべて"],["unread","未読"],["seen","既読"],["favorite","お気に入り"],["watch_later","あとで見る"],["unavailable","取得不能"]]){
      const option=document.createElement("option");option.value=value;option.textContent=label;filter.appendChild(option);
    }
    filter.value=libraryFilter;
    filter.addEventListener("change",function(){libraryFilter=filter.value;libraryOffset=0;librarySelection.clear();showLibrary();});
    const search=document.createElement("input");
    search.type="search";search.maxLength=100;search.value=libraryQuery;
    search.placeholder="タイトル・ブログ・投稿IDで検索";
    search.setAttribute("aria-label","ライブラリを検索");
    const searchButton=document.createElement("button");
    searchButton.type="button";searchButton.textContent="検索";
    const applySearch=function(){
      libraryQuery=search.value.trim();libraryOffset=0;showLibrary();
    };
    searchButton.addEventListener("click",applySearch);
    search.addEventListener("keydown",function(event){
      if(event.key==="Enter"){event.preventDefault();applySearch();}
    });
    controls.appendChild(search);controls.appendChild(searchButton);
    const total=document.createElement("span");total.textContent=String(data.total)+"件";
    const selectedCount=document.createElement("span");
    const updateSelectionCount=function(){
      selectedCount.textContent="選択中："+librarySelection.size+"件（ページ間で保持）";
    };
    updateSelectionCount();
    const bulk=document.createElement("div");bulk.className="library-controls";
    const viewSelected=document.createElement("button");
    viewSelected.type="button";viewSelected.textContent="選択した画像・動画を閲覧";
    viewSelected.addEventListener("click",async function(){
      const ids=Array.from(librarySelection);
      if(!ids.length){display("閲覧する候補を選択してください。","system");return;}
      let selected=[];
      viewSelected.disabled=true;
      try{
        for(let i=0;i<ids.length;i+=5){
          const batch=ids.slice(i,i+5);
          const result=await libraryRequest("/library/selected",{candidate_ids:batch});
          if(result.verified!==true||!Array.isArray(result.items)||
             result.items.length!==batch.length)throw new Error("selection_unverified");
          selected.push(...result.items);
        }
      }catch(error){
        display("選択した候補をすべて読み込めませんでした。選択状態は保持しています。","system");
        return;
      }finally{viewSelected.disabled=false;}
      const panel=document.createElement("section");panel.className="library-viewer";
      const title=document.createElement("h3");title.textContent="選択したメディア";
      panel.appendChild(title);
      const grid=document.createElement("div");grid.className="library-grid";
      const references=[];
      selected.forEach(function(item){
        visibleMedia(item).forEach(function(ref,position){
          references.push({item:item,index:ref.originalIndex,position:position+1,uri:libraryMedia(ref.entry.url),type:ref.entry.type});
        });
      });
      if(!references.length){
        display("選択された候補に閲覧可能なメディア参照がありません。","system");
        return;
      }
      const pager=document.createElement("div");pager.className="library-controls";
      const previous=document.createElement("button");
      previous.type="button";previous.textContent="前の50媒体";
      const next=document.createElement("button");
      next.type="button";next.textContent="次の50媒体";
      const position=document.createElement("span");
      let offset=0;
      const renderMediaPage=function(){
        grid.replaceChildren();
        references.slice(offset,offset+50).forEach(function(ref){
          const card=document.createElement("div");card.className="library-card";
          const button=document.createElement("button");button.type="button";
          button.textContent=ref.item.title+" ("+ref.position+")";
          button.addEventListener("click",function(){libraryView(ref.item,ref.index);});
          card.appendChild(button);
          if(ref.type==="image"){
            const image=document.createElement("img");image.src=ref.uri;image.alt=ref.item.title;
            image.className="library-thumb";image.loading="lazy";image.referrerPolicy="no-referrer";
            card.appendChild(image);
          }else{
            const note=document.createElement("span");
            note.textContent="動画参照（直接再生は未取得）";
            card.appendChild(note);
          }
          const save=document.createElement("button");save.type="button";save.textContent=ref.type==="image"?"画像保存":"MP4保存";
          save.addEventListener("click",()=>mediaSave(ref.item,ref.index,save));card.appendChild(save);
          grid.appendChild(card);
        });
        previous.disabled=offset===0;
        next.disabled=offset+50>=references.length;
        position.textContent=(offset+1)+"～"+Math.min(offset+50,references.length)+
          " / "+references.length+"媒体";
      };
      previous.addEventListener("click",function(){
        offset=Math.max(0,offset-50);renderMediaPage();
      });
      next.addEventListener("click",function(){
        if(offset+50<references.length){offset+=50;renderMediaPage();}
      });
      pager.append(previous,position,next);
      const close=document.createElement("button");close.type="button";
      close.textContent="閉じる";
      close.addEventListener("click",function(){panel.remove();});
      renderMediaPage();
      panel.append(grid,pager,close);
      appendBatchButton(panel,"選択したメディアをすべて保存",async()=>mediaTargets(selected));
      messages.appendChild(panel);messages.scrollTop=messages.scrollHeight;
    });
    bulk.appendChild(viewSelected);
    appendBatchButton(bulk,"選択した投稿を一括保存",async()=>mediaTargets(await selectedMediaItems(Array.from(librarySelection))));
    appendBatchButton(bulk,"表示中の投稿を一括保存",async()=>mediaTargets(data.items));
    appendBatchButton(bulk,"検索・絞り込み全件を一括保存",async()=>mediaTargets(await allFilteredItems(data.filter||"all",data.query||"")));
    const history=document.createElement("button");history.type="button";
    history.textContent="メディア保存履歴";history.addEventListener("click",function(){mediaHistory(0);});
    bulk.appendChild(history);
    for(const [label,field,value] of [["既読にする","seen",true],["未読にする","seen",false],["お気に入り","favorite",true],["お気に入り解除","favorite",false],["あとで見る","watch_later",true],["あとで見る解除","watch_later",false]]){
      const b=document.createElement("button");b.type="button";b.textContent=label;
      b.addEventListener("click",async function(){
        try{
          await libraryUpdate(Array.from(librarySelection),field,value);
          librarySelection.clear();
          await showLibrary();
        }catch(error){
          display("選択項目をまとめて更新できませんでした。変更結果を確認してください。","system");
        }
      });bulk.appendChild(b);
    }
    controls.append(filter,total,selectedCount);
    const cards=document.createElement("div");cards.className="library-grid";
    const checks=[];
    const selectPage=document.createElement("button");selectPage.type="button";selectPage.textContent="表示中をすべて選択";
    const clearPage=document.createElement("button");clearPage.type="button";clearPage.textContent="表示中の選択を解除";
    for(const [button,value] of [[selectPage,true],[clearPage,false]]){
      button.addEventListener("click",()=>{
        for(const entry of checks){
          if(entry.item.state!=="visible")continue;
          entry.check.checked=value;
          if(value)librarySelection.add(entry.item.candidate_id);else librarySelection.delete(entry.item.candidate_id);
        }
        updateSelectionCount();
      });
      controls.appendChild(button);
    }
    for(const item of data.items){
      const card=document.createElement("article");card.className="library-card";
      const check=document.createElement("input");check.type="checkbox";check.checked=librarySelection.has(item.candidate_id);
      check.setAttribute("aria-label",(item.title||item.candidate_id)+"を選択");
      checks.push({item,check});
      check.addEventListener("change",function(){
        if(check.checked)librarySelection.add(item.candidate_id);
        else librarySelection.delete(item.candidate_id);
        updateSelectionCount();
      });
      const name=document.createElement("strong");name.textContent=item.title||"(タイトルなし)";
      const meta=document.createElement("small");meta.textContent=item.blog+" • "+item.date+" • "+(item.seen?"既読":"未読")+
        (item.favorite?" • ★お気に入り":"")+(item.watch_later?" • あとで見る":"");
      card.append(check,name,meta);
      const safePreview=libraryMedia(item.thumbnail_url)||(item.media||[]).map(function(m){return libraryMedia(m.url);}).find(Boolean);
      if(safePreview){
        const img=document.createElement("img");img.className="library-thumb";img.src=safePreview;img.alt="投稿のサムネイル";
        img.loading="lazy";img.referrerPolicy="no-referrer";card.appendChild(img);
      }
      const actions=document.createElement("div");actions.className="library-controls";
      const open=document.createElement("button");open.type="button";open.textContent="閲覧";
      open.disabled=!(item.media||[]).length||item.state!=="visible";
      open.addEventListener("click",function(){libraryView(item,item.last_media_index);});
      actions.appendChild(open);
      appendSaveButtons(actions,item);
      const source=libraryLink(item.url);
      if(source){const a=document.createElement("a");a.href=source;a.target="_blank";a.rel="noopener noreferrer";a.textContent="出典";actions.appendChild(a);}
      card.appendChild(actions);
      cards.appendChild(card);
    }
    if(!data.items.length){
      const empty=document.createElement("p");empty.textContent="該当する保存候補はありません。";cards.appendChild(empty);
    }
    const pager=document.createElement("div");pager.className="library-controls";
    const prev=document.createElement("button");prev.type="button";prev.textContent="前の50件";
    const next=document.createElement("button");next.type="button";next.textContent="次の50件";
    prev.disabled=libraryOffset===0;next.disabled=libraryOffset+data.items.length>=data.total;
    prev.addEventListener("click",function(){libraryOffset=Math.max(0,libraryOffset-50);showLibrary();});
    next.addEventListener("click",function(){libraryOffset+=50;showLibrary();});
    pager.append(prev,next);
    if(data.resume_item&&typeof data.resume_item.candidate_id==="string"){
      const resume=document.createElement("button");resume.type="button";resume.textContent="前回の続き";
      resume.addEventListener("click",function(){
        libraryView(data.resume_item,data.resume_item.last_media_index);
      });pager.appendChild(resume);
    }
    section.append(heading,controls,bulk,cards,pager);
    messages.appendChild(section);messages.scrollTop=messages.scrollHeight;
  }
  libraryButton.addEventListener("click",function(){if(!aiOpen)adminNavigate("operations");showLibrary();});

  const assist=document.getElementById("assist");
  const confirm=document.getElementById("confirm");
  const attachmentPicker=document.getElementById("attachments");
  const attachmentList=document.getElementById("attachment-list");
  const sendButton=document.getElementById("send");
  const pendingFiles=[];
  let recentChatMedia=[];
  let pendingChatMedia=null;
  let explicitMediaPost=false;
  const mediaTools=document.getElementById("chat-media-tools");
  const mediaPostButton=document.getElementById("chat-media-post");
  const mediaState=document.getElementById("chat-media-state");
  const mediaSchedule=document.getElementById("chat-media-schedule");
  const syncMediaSchedule=()=>{
    const queued=mediaState.value==="queue";
    document.getElementById("chat-media-schedule-label").hidden=!queued;
    mediaSchedule.disabled=!queued;
  };
  mediaState.addEventListener("change",syncMediaSchedule);
  syncMediaSchedule();
  const isPostMedia=record=>/^(image\/|audio\/|video\/)/.test(record.media_type||record.type||"")||(!record.media_type&&!record.type&&/\.(png|jpe?g|gif|webp|mp4|mp3)$/i.test(record.name||""));
  document.getElementById("attach-open").addEventListener("click",()=>attachmentPicker.click());
  mediaPostButton.addEventListener("click",()=>{
    if(sending||assistantBusy||pending){display("現在の操作を終了してから投稿してください。添付は保持しています。","system");return;}
    explicitMediaPost=true;
    form.requestSubmit();
  });
  const pendingRevisionJobs=[];
  const revisionUploads=new Map();
  let revisionStage=null;
  let sending=false;
  function refreshAttachmentList(){
    attachmentList.replaceChildren();
    pendingFiles.forEach(function(file,index){
      const chip=document.createElement("div");
      chip.className="attachment-chip";
      if(file.type.startsWith("image/")){
        const image=document.createElement("img");
        const preview=URL.createObjectURL(file);
        image.src=preview;
        image.alt="";
        image.onload=function(){URL.revokeObjectURL(preview);};
        image.onerror=function(){URL.revokeObjectURL(preview);};
        chip.appendChild(image);
      }
      const title=document.createElement("span");
      title.textContent=file.name;
      const remove=document.createElement("button");
      remove.type="button";
      remove.textContent="×";
      remove.setAttribute("aria-label",file.name+"を添付から外す");
      remove.addEventListener("click",function(){
        if(sending||assistantBusy){display("先の操作を処理中です。今回の変更は行っていません。","system");return;}
        pendingFiles.splice(index,1);
        refreshAttachmentList();
      });
      chip.append(title,remove);
      attachmentList.appendChild(chip);
    });
    pendingRevisionJobs.forEach(function(job,index){
      const chip=document.createElement("div");chip.className="attachment-chip";
      const title=document.createElement("span");title.textContent=job.name;
      const remove=document.createElement("button");remove.type="button";remove.textContent="×";
      remove.setAttribute("aria-label",job.name+"を添付から外す");
      remove.addEventListener("click",function(){if(sending||assistantBusy){display("先の操作を処理中です。今回の変更は行っていません。","system");return;}pendingRevisionJobs.splice(index,1);refreshAttachmentList();});
      chip.append(title,remove);attachmentList.appendChild(chip);
    });
    if(!pendingFiles.length)recentChatMedia.forEach((record,index)=>{
      const chip=document.createElement("div");chip.className="attachment-chip";
      const name=document.createElement("span");name.textContent="投稿用: "+record.name;
      const remove=document.createElement("button");remove.type="button";remove.textContent="×";remove.setAttribute("aria-label",record.name+"を投稿対象から外す");
      remove.addEventListener("click",()=>{if(sending||assistantBusy)return;recentChatMedia.splice(index,1);refreshAttachmentList();});
      chip.append(name,remove);attachmentList.appendChild(chip);
    });
    mediaTools.hidden=!(pendingFiles.some(isPostMedia)||recentChatMedia.length);
    mediaPostButton.disabled=!pendingFiles.length&&!recentChatMedia.length;
    instruction.required=pendingFiles.length===0&&recentChatMedia.length===0;
  }
  attachmentPicker.addEventListener("change",function(){
    if(sending||assistantBusy){attachmentPicker.value="";display("処理中のため追加添付は受け付けていません。処理後に選択してください。","system");return;}
    const chosen=Array.from(attachmentPicker.files||[]);
    for(const file of chosen){
      if(pendingFiles.length+pendingRevisionJobs.length>=5){display("添付は一度に5件までです。","system");break;}
      const limit=isPostMedia(file)?(/^image\//.test(file.type)||/\.(png|jpe?g|gif|webp)$/i.test(file.name)?32:64):8;
      if(file.size===0||file.size>limit*1024*1024){
        display(file.name+"：添付できるサイズは1件"+limit+"MBまでです。","system");
        continue;
      }
      if(file.name.length>120){
        display("ファイル名が長すぎるため添付できません。","system");
        continue;
      }
      pendingFiles.push(file);
    }
    attachmentPicker.value="";
    refreshAttachmentList();
  });
  function fileBase64(file){
    return new Promise(function(resolve,reject){
      const reader=new FileReader();
      reader.onload=function(){
        const data=String(reader.result||"");
        if(!data.includes(","))reject(new Error("invalid_file"));
        else resolve(data.slice(data.indexOf(",")+1));
      };
      reader.onerror=function(){reject(new Error("read_failed"));};
      reader.readAsDataURL(file);
    });
  }
  async function uploadAttachment(file){
    if(isPostMedia(file)&&file.size>8*1024*1024){
      const response=await fetch("/attachments/media?"+new URLSearchParams({name:file.name}),{
        method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/octet-stream"},body:file});
      if(!response.ok)throw new Error("upload_failed");
      return response.json();
    }
    const encoded=await fileBase64(file);
    const response=await fetch("/attachments",{
      method:"POST",
      credentials:"same-origin",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name:file.name,data:encoded})
    });
    if(!response.ok)throw new Error("upload_failed");
    return response.json();
  }
  function displayAttachments(records){
    if(!records.length)return;
    const bubble=document.createElement("div");
    bubble.className="message user attachment-message";
    for(const record of records){
      const row=document.createElement("div");
      row.className="sent-attachment";
      if(record.media_type.startsWith("image/")){
        const img=document.createElement("img");
        img.src="/attachments/"+encodeURIComponent(record.id);
        img.alt=record.name;
        row.appendChild(img);
      }
      const text=document.createElement("span");
      text.textContent=record.name;
      row.appendChild(text);
      if(/^(image\/|audio\/|video\/)/.test(record.media_type)&&/^[0-9a-f]{32}$/.test(record.id)){
        const ref=document.createElement("button");
        ref.type="button";ref.textContent="このメディアを投稿に使う";
        ref.addEventListener("click",()=>{
          if(sending||assistantBusy||pending||pendingFiles.length){display("進行中の操作または新規添付を先に完了してください。","system");return;}
          if(recentChatMedia.some(item=>item.id===record.id)){instruction.focus();return;}
          if(recentChatMedia.length>=5){display("添付は一度に5件までです。","system");return;}
          recentChatMedia.push(record);refreshAttachmentList();instruction.focus();
        });
        row.appendChild(ref);
      }
      bubble.appendChild(row);
    }
    messages.appendChild(bubble);
    messages.scrollTop=messages.scrollHeight;
  }
  const goalButtons=Array.from(document.querySelectorAll("#goal-grid .goal"));
  goalButtons.forEach(function(button){
    button.addEventListener("click",function(){
      const goal=button.dataset.goal;
      if(pending){
        display("進行中の操作があります。回答または中断後にショートカットを開始できます。","system");
        return;
      }
      post({message:goal,goals:[goal]},false,true);
    });
  });
  let lastText="";
  let pending=null;
  let pendingState=null;
  let tagImportPending=false;
  let assistantBusy=false;
  let lastRequest=null;
  function display(text,role){
    const item=document.createElement("div");
    item.className="message "+role;
    item.textContent=text;
    messages.appendChild(item);
    messages.scrollTop=messages.scrollHeight;
  }
  // Render only the bounded, server-defined contract. No model HTML is interpreted.
  function renderDraftMedia(data){
    const ids=function(value){
      return Array.isArray(value)?value.filter(function(id){
        return typeof id==="string"&&/^[0-9a-f]{32}$/.test(id);
      }).slice(0,5):[];
    };
    const images=ids(data.attachment_ids);
    const videos=ids(data.media_job_ids);
    if(!images.length&&!videos.length)return;
    const section=document.createElement("section");
    section.className="result-view";
    const heading=document.createElement("h3");
    heading.textContent="保存済み添付プレビュー";
    section.appendChild(heading);
    function append(id,video){
      const row=document.createElement("div");
      row.className="library-viewer-media";
      const element=document.createElement(video?"video":"img");
      const error=document.createElement("p");
      error.hidden=true;error.textContent="保存済みファイルを表示できませんでした。";
      element.addEventListener("error",function(){
        element.hidden=true;
        if(video){
          // MediaSave jobs may also contain images. Reuse the authenticated
          // file endpoint; do not assume every saved job is a video.
          const image=document.createElement("img");
          image.alt="保存済み画像";image.loading="lazy";
          image.addEventListener("error",function(){error.hidden=false;image.hidden=true;});
          image.src=element.src;row.appendChild(image);
        }else error.hidden=false;
      },{once:true});
      if(video){
        element.controls=true;element.preload="none";element.setAttribute("playsinline","");
      }else{
        element.alt="保存済み画像";element.loading="lazy";
      }
      element.src=video?"/media/file/"+id+"?preview=1":"/attachments/"+id;
      row.appendChild(element);row.appendChild(error);section.appendChild(row);
    }
    images.forEach(function(id){append(id,false);});
    videos.forEach(function(id){append(id,true);});
    messages.appendChild(section);
    messages.scrollTop=messages.scrollHeight;
  }
  const patrolGroups=new Map();
  function renderView(view){
    if(view&&view.status==="connected"){
      if(view.kind==="library_page"){
        libraryQuery=view.data.query||"";libraryFilter=view.data.filter||"all";libraryOffset=view.data.offset||0;
        showLibrary(view.data);return;
      }
      if(view.kind==="library_viewer"){
        libraryView(view.item,view.index);return;
      }
      if(view.kind==="library_source"){
        const source=libraryLink(view.item.url);
        if(source){const a=document.createElement("a");a.href=source;a.target="_blank";a.rel="noopener noreferrer";a.textContent="元の投稿を開く";messages.appendChild(a);}
        return;
      }
      if(view.kind==="follow_candidates"){
        showFollowCandidates(0,null,view);return;
      }
      if(view.kind==="media_history"){
        mediaHistoryQuery=view.candidate_id||"";mediaHistory(view.data.offset,null,view.data);return;
      }
      if(view.kind==="analytics_download"&&["today","week","month"].includes(view.period)){
        const a=document.createElement("a");a.href="/analytics/report?period="+encodeURIComponent(view.period);
        a.textContent="CSVレポートを取得";messages.appendChild(a);return;
      }
      if(view.kind==="media_download"&&/^[0-9a-f]{32}$/.test(view.id)){
        const a=document.createElement("a");a.href="/media/file/"+view.id;
        a.textContent="保存済みファイルを取得";messages.appendChild(a);return;
      }
    }
    if(view&&view.kind==="draft_cards"&&view.status==="connected"&&Array.isArray(view.cards)){
      for(const card of view.cards){
        if(!card||!card.data)continue;
        const data=card.data;
        if(data.verified!==true||typeof data.text!=="string"||!(/^[0-9a-f]{32}$/.test(data.draft_id)))continue;
        const section=document.createElement("section");section.className="result-view draft-result";
        const heading=document.createElement("h3");heading.textContent=String(card.label||"下書き");
        const state=document.createElement("p");state.textContent="保存済み原稿・公開は別の操作";
        const body=document.createElement("div");body.className="draft-result-text";body.textContent=data.text;
        const controls=document.createElement("div");controls.className="draft-actions";
        const copy=document.createElement("button");copy.type="button";copy.textContent="コピー";
        copy.addEventListener("click",async()=>{
          try{await navigator.clipboard.writeText(data.text);copy.textContent="コピー済み";}
          catch(error){display("コピーできませんでした。原稿を選択してコピーしてください。","system");}
        });
        const edit=document.createElement("button");edit.type="button";edit.textContent="編集する";edit.disabled=data.locked===true;
        edit.addEventListener("click",async()=>{
          if(!aiOpen){await openDashboardAction("publisher.02",{draft_id:data.draft_id,text:data.text,expected_text:data.text});return;}
          if(sending||assistantBusy||saveDraft.disabled||pendingState){display("先の操作を完了または中断してから編集してください。入力は変更していません。","system");return;}
          edit.disabled=true;
          try{
            const fresh=await draftRequest("/drafts/"+encodeURIComponent(data.draft_id)+"/preview","GET");
            if(fresh.verified!==true||fresh.draft_id!==data.draft_id||fresh.locked===true||typeof fresh.text!=="string")throw new Error("draft_changed");
            resetDraftEdit();editingDraftId=fresh.draft_id;editingOriginalText=fresh.text;
            instruction.value=fresh.text;saveDraft.textContent="変更を保存";instruction.focus();
            display("保存済み原稿を編集します。公開はしていません。","system");
          }catch(error){display("下書きの現在状態を確認できません。編集は開始していません。","system");}
          finally{edit.disabled=false;}
        });
        controls.append(copy,edit);
        section.append(heading,state,body);
        if(Array.isArray(data.tags)&&data.tags.length){
          const tags=document.createElement("p");tags.className="draft-result-tags";
          tags.textContent=data.tags.map(tag=>"#"+String(tag).replace(/^#/,"")).join(" ");section.appendChild(tags);
        }
        if(Array.isArray(card.buttons)&&card.buttons.length){
          const buttons=document.createElement("div");buttons.className="draft-button-preview";
          const label=document.createElement("p");label.textContent="Telegramボタン（プレビュー）";buttons.appendChild(label);
          for(const row of card.buttons){if(!Array.isArray(row))continue;
            const line=document.createElement("div");line.className="draft-button-preview-row";
            for(const item of row){if(!item||typeof item.text!=="string")continue;
              const cell=document.createElement("span");cell.textContent=item.text;line.appendChild(cell);}
            buttons.appendChild(line);
          }
          section.appendChild(buttons);
        }
        section.appendChild(controls);messages.appendChild(section);
        renderDraftMedia(data);
      }
      return;
    }
    if(view&&view.kind==="draft_preview"&&view.status==="connected"){
      renderDraftMedia(view);return;
    }
    if(!view||view.kind!=="records"||view.status!=="connected"||
       !Array.isArray(view.columns)||!Array.isArray(view.rows))return;
    // A registered tag may arrive in several official API pages. Keep a
    // single result panel per tag and merge by verified candidate identity.
    const group=view.action==="tumblr.discover"&&typeof view.patrol_group==="string"?view.patrol_group:null;
    const prior=group?patrolGroups.get(group):null;
    if(group){
      const items=new Map();
      for(const row of [...(prior?.rows||[]),...view.rows]){
        if(row&&typeof row.candidate_id==="string")items.set(row.candidate_id,row);
        else if(row&&followName(row.blog))items.set("blog:"+row.blog,row);
      }
      const merged=[...items.values()];
      view={...view,rows:merged,total:merged.length,truncated:false};
    }
    const allowed=new Set(["title","type","date","url","label","value","period","name","status","thumbnail_url","rank","cohort","quantity","account_names","result_checked","uuid","is_admin","is_moderator","is_following_you","followed","is_mutual"]);
    const columns=Array.from(new Set(view.columns.filter(function(key){return typeof key==="string"&&allowed.has(key);})));
    if(!columns.length)return;
    const labels={title:"タイトル",type:"種類",date:"日付",url:"リンク",label:"項目",value:"値",period:"期間",name:"名前",status:"状態",thumbnail_url:"画像",rank:"抽選順位（0始まり）",account_names:"アカウント名（応募時）",cohort:"応募区分",quantity:"賞品個数",result_checked:"結果確認",uuid:"UUID",is_admin:"管理者",is_moderator:"モデレーター",is_following_you:"自分へのフォロー",followed:"フォロー済み",is_mutual:"相互フォロー"};
    const section=document.createElement("section");
    section.className=view.action==="tumblr.discover"?"result-view discovery-results":"result-view";
    const heading=document.createElement("h3");
    heading.textContent=String(view.title||"取得結果").slice(0,100);
    section.appendChild(heading);
    if(typeof view.shipping_campaign==="string"&&view.shipping_campaign.length>=1&&view.shipping_campaign.length<=100){
      const shipping=document.createElement("a");
      shipping.href="/campaigns/shipping?"+new URLSearchParams({campaign:view.shipping_campaign});
      shipping.textContent="発送先を確認（運営者専用）";shipping.rel="noopener noreferrer";
      section.appendChild(shipping);
      shipping.target="_blank";
      const control=document.createElement("div");control.className="draft-actions shipping-controls";
      section.appendChild(control);
      renderShippingControls(control,view.shipping_campaign,()=>refreshAdmin());
    }
    const rows=view.rows.filter(function(item){return item&&typeof item==="object"&&!Array.isArray(item);});
    const pageSize=view.action==="tumblr.discover"?50:25;let pageIndex=prior?Math.min(Number(prior.section.dataset.pageIndex)||0,Math.max(0,Math.ceil(rows.length/pageSize)-1)):0;
    const visibleRows=()=>rows.slice(pageIndex*pageSize,(pageIndex+1)*pageSize);
    const candidateActions=view.candidate_selection===true&&Array.isArray(view.candidate_actions)?new Set(view.candidate_actions):null;
    const canSelect=(!candidateActions||candidateActions.has("follow"))&&view.action==="tumblr.discover"&&rows.some(r=>followName(r.blog));
    const selection=candidateActions?new Set():followSelection;
    if(canSelect){
      if(candidateActions)activeFollowSelection=selection;
      followControls(section,()=>visibleRows().map(r=>r.blog),selection);
    }
    if(Array.isArray(view.metrics)&&view.metrics.length){
      const summary=document.createElement("div");summary.className="result-metrics";
      for(const metric of view.metrics){
        if(!metric||typeof metric.label!=="string"||!(typeof metric.value==="string"||typeof metric.value==="number"))continue;
        const card=document.createElement("div"),label=document.createElement("small"),value=document.createElement("strong");
        label.textContent=metric.label;value.textContent=String(metric.value);card.append(label,value);summary.appendChild(card);
      }
      if(summary.children.length)section.appendChild(summary);
    }
    if(!rows.length){
      const empty=document.createElement("p");
      empty.textContent="取得できた表示項目はありません。";
      section.appendChild(empty);
    }else{
      const scroll=document.createElement("div");scroll.className="result-scroll";
      const table=document.createElement("table");table.className="result-table";
      const head=document.createElement("thead"),header=document.createElement("tr");
      if(canSelect){const th=document.createElement("th");th.textContent="選択";header.appendChild(th);}
      columns.forEach(function(key){const th=document.createElement("th");th.textContent=labels[key];header.appendChild(th);});
      head.appendChild(header);table.appendChild(head);
      const body=document.createElement("tbody");
      function paintRows(){
      body.replaceChildren();
      visibleRows().forEach(function(record){
        const tr=document.createElement("tr");
        if(canSelect){const cell=document.createElement("td");cell.dataset.label="選択";if(followName(record.blog))cell.appendChild(followChoice(record.blog,selection));tr.appendChild(cell);}
        columns.forEach(function(key){
          const td=document.createElement("td"),value=String(record[key]??"");
          td.dataset.label=labels[key]||key;
          if(key==="status")td.className="result-status";
          if(key==="thumbnail_url"&&value){
            try{
              const thumb=new URL(value);
              const host=thumb.hostname.toLowerCase();
              if(thumb.protocol!=="https:"||thumb.username||thumb.password||
                 !(host==="media.tumblr.com"||host.endsWith(".media.tumblr.com")))throw new Error("bad_thumbnail");
              const img=document.createElement("img");
              img.src=thumb.href;img.alt="投稿サムネイル";img.loading="lazy";img.referrerPolicy="no-referrer";
              img.className="result-thumbnail";
              td.appendChild(img);
            }catch(error){td.textContent="—";}
          }else if(key==="url"&&/^https:\/\/[^\s/@]+(?:\:[0-9]+)?(?:[/?#]|$)/i.test(value)){
            try{
              const url=new URL(value);
              if(url.protocol!=="https:"||url.username||url.password)throw new Error("bad_url");
              const link=document.createElement("a");link.href=url.href;link.target="_blank";link.rel="noopener noreferrer";link.textContent="開く";
              if(view.action==="tumblr.discover"&&typeof record.candidate_id==="string"&&
                 /^[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}$/.test(record.candidate_id)){
                const [blog,id]=record.candidate_id.split(":");
                const canonical=new URL(url.href);
                canonical.host="www.tumblr.com";canonical.port="";canonical.pathname="/"+blog+"/"+id;
                canonical.search="";canonical.hash="";
                link.href=canonical.href;
                link.textContent="本投稿を開く";
                const fallback=document.createElement("a");
                const blogPost=new URL(canonical.href);
                blogPost.host=blog+".tumblr.com";blogPost.pathname="/post/"+id;
                fallback.href=blogPost.href;
                fallback.target="_blank";fallback.rel="noopener noreferrer";fallback.textContent="ブログ側で開く";
                td.appendChild(fallback);
              }
              td.appendChild(link);
              if(view.action==="tumblr.discover"&&typeof record.blog==="string"&&
                 /^[a-z0-9][a-z0-9-]{0,62}$/.test(record.blog)){
                const exclude=document.createElement("button");
                exclude.type="button";
                exclude.textContent="除外";
                exclude.className="discovery-exclude";
                exclude.setAttribute("aria-label",record.blog+"を候補から除外");
                exclude.addEventListener("click",async function(){
                  if(!window.confirm(record.blog+"をこのアプリの発見候補から除外しますか？ Tumblr側ではブロックしません。"))return;
                  exclude.disabled=true;
                  try{
                    const response=await fetch("/discovery/exclude",{
                      method:"POST",credentials:"same-origin",
                      headers:{"Content-Type":"application/json"},
                      body:JSON.stringify({blog:record.blog})
                    });
                    if(!response.ok)throw new Error("exclude_failed");
                    removeFollowTarget(record.blog);tr.remove();
                    display("候補を除外しました。Tumblr側のアカウント操作はしていません。","system");
                  }catch(error){
                    display("候補の除外に失敗しました。変更していません。","system");
                    exclude.disabled=false;
                  }
                });
                td.appendChild(exclude);
                if(record.type==="blog"){
                  const inspect=document.createElement("button");
                  inspect.type="button";
                  inspect.className="discovery-exclude";
                  inspect.textContent="投稿を見る";
                  inspect.setAttribute("aria-label",record.blog+"の投稿候補を取得");
                  inspect.addEventListener("click",function(){
                    inspect.disabled=true;
                    post({selected_action:"tumblr.discover",selected_target:"blog:"+record.blog}).finally(function(){inspect.disabled=false;});
                  });
                  td.appendChild(inspect);
                }
                if(typeof record.candidate_id==="string"&&
                   /^[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}$/.test(record.candidate_id)){
                  const check=document.createElement("button");
                  check.type="button";
                  check.className="discovery-exclude";
                  check.textContent="状態確認";
                  check.setAttribute("aria-label","この投稿が閲覧できるか1件だけ確認");
                  check.addEventListener("click",async function(){
                     check.disabled=true;
                    try{
                      const response=await fetch("/discovery/recheck",{
                        method:"POST",credentials:"same-origin",
                        headers:{"Content-Type":"application/json"},
                        body:JSON.stringify({candidate_id:record.candidate_id})
                      });
                      if(!response.ok)throw new Error("recheck_unavailable");
                      const result=await response.json();
                      if(result.verified!==true)throw new Error("unverified");
                      if(result.state==="unavailable"){
                        tr.remove();
                        display("この投稿は現在、公式APIから取得できません。保存状態を更新しました。","system");
                      }else if(result.state==="visible"){
                        display("投稿1件の閲覧可能状態を確認しました。","system");
                      }else throw new Error("unknown_state");
                    }catch(error){
                      display("投稿状態を確認できません。通信制限・認証・公開状態を確認してください。勝手に削除扱いにはしていません。","system");
                    }finally{check.disabled=false;}
                  });
                  td.appendChild(check);
                }
                // Each action only creates a verified-target proposal. The
                // Assistant renders a second explicit confirmation before
                // any provider write; selected bulk follow has its own one-time approval.
                const engagement=record.type==="blog"
                  ? [["engagement.follow","フォロー","blog",record.blog]]
                  : (typeof record.candidate_id==="string"&&
                     /^[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}$/.test(record.candidate_id)
                      ? [["engagement.like","スキ","post",record.candidate_id],
                         ["engagement.reblog","リブログ","post",record.candidate_id],
                         ["engagement.follow","フォロー","blog",record.blog]]
                      : []);
                engagement.filter(spec=>!candidateActions||candidateActions.has(spec[0].split(".")[1])).forEach(function(spec){
                  const button=document.createElement("button");
                  button.type="button";
                  button.className="discovery-exclude";
                  button.textContent=spec[1];
                  button.setAttribute("aria-label",record.blog+"への"+spec[1]+(spec[0]==="engagement.follow"?"を実行":"を事前確認"));
                  button.addEventListener("click",function(){
                    button.disabled=true;
                    const payload=spec[0]==="engagement.follow"?{message:spec[3]+"をフォローして"}:{selected_action:spec[0],selected_target:spec[3]};
                    post(payload,false,spec[0]==="engagement.follow")
                      .finally(function(){button.disabled=false;});
                  });
                  td.appendChild(button);
                });
                if(!candidateActions&&typeof record.candidate_id==="string"&&
                   /^[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}$/.test(record.candidate_id)){
                  const reblogDraft=document.createElement("button");
                  reblogDraft.type="button";
                  reblogDraft.className="discovery-exclude";
                  reblogDraft.textContent="リブログ下書き";
                  reblogDraft.addEventListener("click",async function(){
                    const comment=window.prompt("リブログに添える本文。Tumblrへは送信しません。");
                    if(!comment||!comment.trim())return;
                    reblogDraft.disabled=true;
                    try{
                      const response=await fetch("/catalog-operations",{
                        method:"POST",credentials:"same-origin",
                        headers:{"Content-Type":"application/json"},
                        body:JSON.stringify({action:"engagement.02",
                          candidate_id:record.candidate_id,comment:comment.trim()})});
                      if(!response.ok)throw new Error("reblog_draft_failed");
                      const saved=await response.json();
                      if(saved.published!==false||saved.external_publication!==false)
                        throw new Error("reblog_draft_unverified");
                      display("リブログ下書きを保存しました。公開はしていません。","system");
                    }catch(error){
                      display("リブログ下書きを保存できませんでした。Tumblrへは送信していません。","system");
                    }finally{reblogDraft.disabled=false;}
                  });
                  td.appendChild(reblogDraft);
                  appendBatchButton(td,"画像・動画保存",async()=>mediaTargets(await selectedMediaItems([record.candidate_id])));
                }
              }
            }catch(error){td.textContent="リンク無効";}
          }else{td.textContent=value||"—";}
          if(key==="title"&&Number.isSafeInteger(record.result_index))td.prepend(document.createTextNode(record.result_index+"番："));
          tr.appendChild(td);
        });
        body.appendChild(tr);
      });
      }
      table.appendChild(body);scroll.appendChild(table);section.appendChild(scroll);
      const pager=document.createElement("div");pager.className="result-pager";
      const prev=document.createElement("button"),next=document.createElement("button"),count=document.createElement("span");
      prev.type=next.type="button";prev.textContent="前へ";next.textContent="次へ";count.setAttribute("role","status");
      function paint(){section.dataset.pageIndex=String(pageIndex);paintRows();prev.disabled=pageIndex===0;next.disabled=(pageIndex+1)*pageSize>=rows.length;
        count.textContent=(pageIndex*pageSize+1)+"〜"+Math.min(rows.length,(pageIndex+1)*pageSize)+" / "+rows.length+"件"+(view.truncated?"（取得範囲のみ）":"");}
      prev.addEventListener("click",()=>{if(pageIndex>0){pageIndex--;paint();}});
      next.addEventListener("click",()=>{if((pageIndex+1)*pageSize<rows.length){pageIndex++;paint();}});
      pager.append(prev,count,next);section.appendChild(pager);paint();
    }
    // Data-derived chart, not AI-generated media. Only verified numeric analytics rows.
    if((view.action==="analytics.get_summary"||view.action==="analytics.04"||view.action==="analytics.06"||view.action==="analytics.07"||view.action==="analytics.09")&&rows.length){
      const numeric=rows.slice(0,20).map(function(record){
        const raw=String(record.value??"").replace(/,/g,"");
        return {label:String(record.label??"").slice(0,60),value:/^-?\d+(?:\.\d+)?$/.test(raw)?Number(raw):NaN};
      }).filter(function(item){return item.label&&Number.isFinite(item.value)&&item.value>=0;});
      const peak=Math.max(0,...numeric.map(function(item){return item.value;}));
      if(peak>0){
        const chart=document.createElement("div");chart.className="result-chart";
        chart.setAttribute("role","img");chart.setAttribute("aria-label","集計結果の棒グラフ");
        numeric.forEach(function(item){
          const line=document.createElement("div");line.className="result-bar-row";
          const label=document.createElement("span");label.textContent=item.label;
          const track=document.createElement("div");track.className="result-bar-track";
          const fill=document.createElement("div");fill.className="result-bar-fill";
          fill.style.width=(item.value/peak*100).toFixed(2)+"%";
          track.appendChild(fill);
          const number=document.createElement("span");number.textContent=String(item.value);
          line.append(label,track,number);chart.appendChild(line);
        });
        section.appendChild(chart);
      }
    }
    if(view.action==="tumblr.discover"&&view.related_basis==="observed_cooccurring_tags"&&
       Array.isArray(view.related_tags)){
      const intro=document.createElement("p");
      intro.textContent="取得済み投稿で一緒に使われたタグ（実測回数）";
      section.appendChild(intro);
      if(!view.related_tags.length){
        const empty=document.createElement("p");
        empty.textContent="関連タグは確認できませんでした。推測で追加しません。";
        section.appendChild(empty);
      }
      // Keep the view compact without hiding the ninth or later real tag.
      // "さらに表示" only reveals already verified local results; no API call.
      const tagList=document.createElement("div");
      section.appendChild(tagList);
      let shown=0;
      const more=document.createElement("button");
      more.type="button";
      more.className="discovery-next";
      more.textContent="関連タグをさらに表示";
      function showMoreRelated(){
        const until=Math.min(shown+8,view.related_tags.length);
        for(;shown<until;shown++){
          const item=view.related_tags[shown];
          if(!item||typeof item.tag!=="string"||
             !Number.isInteger(item.count)||item.count<1||
             item.target!=="tag:"+item.tag||item.tag.length>64)continue;
          const button=document.createElement("button");
          button.type="button";
          button.className="discovery-next";
          button.textContent="#"+item.tag+" ("+item.count+"件)";
          button.setAttribute("aria-label","関連タグ "+item.tag+" の公開投稿を取得");
          button.addEventListener("click",function(){
            button.disabled=true;
            post({selected_action:"tumblr.discover",selected_target:item.target}).finally(function(){button.disabled=false;});
          });
          tagList.appendChild(button);
        }
        more.hidden=shown>=view.related_tags.length;
      }
      more.addEventListener("click",showMoreRelated);
      showMoreRelated();
      if(!more.hidden)section.appendChild(more);
    }
    if(view.action==="tumblr.list_posts"&&Number.isInteger(view.page_offset)){
      const line=document.createElement("p");
      const last=view.page_offset+(view.page_size||0);
      line.textContent="本人投稿 "+(view.page_size?view.page_offset+1:0)+"～"+last+
        " / "+(view.total_verified===true?view.total+"件":"総数未確認");
      section.appendChild(line);
      const pager=document.createElement("div");
      pager.className="draft-actions";
      [["prev_target","前の投稿20件"],["next_target","次の投稿20件"]]
        .forEach(function(entry){
          const target=view[entry[0]];
          if(typeof target!=="string"||!/^posts:(0|[1-9][0-9]{0,13})$/.test(target))return;
          const button=document.createElement("button");
          button.type="button";button.textContent=entry[1];
          button.addEventListener("click",function(){
            button.disabled=true;
            post({selected_action:"tumblr.list_posts",selected_target:target})
              .finally(function(){button.disabled=false;});
          });
          pager.appendChild(button);
        });
      if(pager.children.length)section.appendChild(pager);
    }
    if(view.action==="tumblr.discover"&&!candidateActions){
      const ids=rows.map(r=>r.candidate_id).filter(id=>typeof id==="string"&&/^[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}$/.test(id));
      if(ids.length){
        appendBatchButton(section,"表示中の投稿を一括保存",async()=>mediaTargets(await selectedMediaItems(visibleRows().map(r=>r.candidate_id).filter(id=>ids.includes(id)))));
        if(rows.length>pageSize)appendBatchButton(section,"今回取得した投稿をすべて保存",async()=>mediaTargets(await selectedMediaItems(ids)));
      }
    }
    if(view.api_page===true&&/^tumblr_api\.[a-z_]+$/.test(view.operation_id||"")&&view.next_fields&&typeof view.next_fields==="object"){
      const next=document.createElement("button");next.type="button";next.textContent="公式APIから次のページを取得";
      next.addEventListener("click",()=>{next.disabled=true;post({catalog_action:view.operation_id,catalog_payload:view.next_fields},false,true).finally(()=>{next.disabled=false;});});section.appendChild(next);
    }
    if(view.action==="engagement.06"){
      const history=document.createElement("button");
      history.type="button";history.textContent="交流履歴の全件・操作詳細";
      history.addEventListener("click",function(){showEngagementHistory(0,section);});
      section.appendChild(history);
    }
    if(view.action==="tumblr.discover"&&
       Number.isInteger(view.stored_total)&&Number.isInteger(view.stored_offset)){
      const progress=document.createElement("p");
      progress.textContent="保存済み候補 "+(view.stored_total?view.stored_offset+1:0)+"～"+
        Math.min(view.stored_offset+(view.source_rows_count||view.rows.length),view.stored_total)+
        " / "+view.stored_total+"件";
      section.appendChild(progress);
      if(Number.isSafeInteger(view.duplicate_count)&&view.duplicate_count>0){
        const note=document.createElement("p");note.textContent="既出の投稿 "+view.duplicate_count+"件は重複表示していません。";section.appendChild(note);
      }
      const pager=document.createElement("div");
      pager.className="draft-actions";
      [["stored_prev_target","保存済みの前100件"],
       ["stored_next_target","保存済みの次100件"]].forEach(function(entry){
        const target=view[entry[0]];
        if(typeof target!=="string"||!/^saved:[0-9]+:(following:following|followers:followers|tag:|related:|blog:)/.test(target))return;
        const button=document.createElement("button");
        button.type="button";button.textContent=entry[1];
        button.addEventListener("click",function(){
          button.disabled=true;
          post({selected_action:"tumblr.discover",selected_target:target})
            .finally(function(){button.disabled=false;});
        });
        pager.appendChild(button);
      });
      section.appendChild(pager);
    }else if(view.truncated){
      const note=document.createElement("p");
      note.textContent="結果が多いため一部を表示しています。";section.appendChild(note);
    }
    if(view.action==="tumblr.discover"&&typeof view.next_target==="string"){
      if(view.from_cache){
        const note=document.createElement("p");
        note.textContent="保存済み候補を表示しています。新しいAPI検索は実行していません。";
        section.appendChild(note);
      }
      if(view.complete){
        const note=document.createElement("p");
        note.textContent=view.from_cache?"保存済みの取得範囲は確認済みです。今回の新着取得は未実行です。":"この結果の取得範囲は確認済みです。全登録タグの巡回完了を示すものではありません。";
        section.appendChild(note);
        const refresh=document.createElement("button");
        refresh.type="button";
        refresh.className="discovery-next";
        refresh.textContent="新しく確認";
        refresh.addEventListener("click",function(){
          refresh.disabled=true;
          if(aiOpen){
            const text="検索して 対象: refresh:"+view.next_target;
            post({message:text}).finally(()=>{refresh.disabled=false;});
          }else{directScan(view.next_target,true);refresh.disabled=false;}
        });
        section.appendChild(refresh);
      }else{
        const next=document.createElement("button");
        next.type="button";
        next.className="discovery-next";
        next.textContent="続きを取得";
        next.setAttribute("aria-label","保存された巡回位置から次の候補を取得");
        next.addEventListener("click",function(){
          next.disabled=true;
          if(aiOpen){
            const text="検索して 対象: "+view.next_target;
            post({message:text}).finally(()=>{next.disabled=false;});
          }else{directScan(view.next_target,false);next.disabled=false;}
        });
        section.appendChild(next);
      }
    }
    if(group){if(prior?.section?.isConnected)prior.section.replaceWith(section);else messages.appendChild(section);patrolGroups.set(group,{section,rows});}
    else messages.appendChild(section);
    messages.scrollTop=messages.scrollHeight;
  }
  // Plans come from the authenticated server's bounded action contract.
  // A visible choice and an explicit target are required before dispatch.
  // Reuse the six-goal chat surface for locally implemented owner modules.
  // These controls do not claim that external Tumblr/GATE/MPB is verified.
  async function showEngagementHistory(offset=0,oldPanel=null){
    try{
      const response=await fetch("/engagement/history?offset="+offset+"&limit=50",{
        credentials:"same-origin"});
      if(!response.ok)throw new Error("engagement_history_unavailable");
      const data=await response.json();
      if(data.verified!==true||!Array.isArray(data.items))throw new Error("not_verified");
      const panel=document.createElement("section");panel.className="result-view";
      const title=document.createElement("h3");title.textContent="交流履歴（保存済みの操作記録）";
      panel.appendChild(title);
      const intro=document.createElement("p");
      intro.textContent="確認済み・送信中・結果不明を区別。公開反応総数ではありません。"+
        " 全"+data.total+"件";
      panel.appendChild(intro);
      data.items.forEach(function(entry){
        const row=document.createElement("div");row.className="library-controls";
        const label=document.createElement("span");
        label.textContent=entry.action+" / "+entry.target+" / "+(entry.state==="undo_only"?"直接解除":entry.state)+
          (entry.undone===true?" / 取り消し済み":
           entry.undo_state==="sent"?" / 取消送信済み・未確認":
           entry.undo_state==="reserved"?" / 取消結果不明・再送不可":"");
        row.appendChild(label);
        if(entry.undone!==true&&["reserved","sent"].includes(entry.undo_state)&&
            ["engagement.like","engagement.follow"].includes(entry.action)&&
            (entry.state==="undo_only"||entry.undo_state==="reserved")){
          const check=document.createElement("button");
          check.type="button";check.textContent="解除状態を照合（再送なし）";
          check.addEventListener("click",()=>{check.disabled=true;post({catalog_action:entry.action==="engagement.follow"?"tumblr_api.unfollow":"tumblr_api.unlike",catalog_payload:{target:entry.target}},false,true).finally(()=>{check.disabled=false;});});
          row.appendChild(check);
        }
        if(entry.state==="verified"&&entry.undone!==true&&entry.undo_state!=="reserved"){
          const undo=document.createElement("button");
          const reconcile=entry.undo_state==="sent";
          undo.type="button";undo.textContent=reconcile?"取り消し結果を確認":"操作を取り消す";
          undo.addEventListener("click",async function(){
            if(!window.confirm(reconcile?"取消結果を公式APIで読み取りますか？ 再送しません。":"確認済みのこの操作を公式APIで1件取り消しますか？"))return;
            undo.disabled=true;
            try{
              const response=await fetch("/catalog-operations",{
                method:"POST",credentials:"same-origin",
                headers:{"Content-Type":"application/json"},
                body:JSON.stringify({action:"engagement.07",
                  engagement_action:entry.action,target:entry.target})});
              if(!response.ok)throw new Error("undo_failed");
              const result=await response.json();
              if(result.verified!==true||result.state!=="undone")throw new Error("undo_unverified");
              display("操作の取り消しを確認しました。","system");
              showEngagementHistory(offset,panel);
            }catch(error){
              display("取り消しを確認できませんでした。成功したことにはしません。","system");
              undo.disabled=false;
            }
          });
          row.appendChild(undo);
        }
        panel.appendChild(row);
      });
      const pager=document.createElement("div");pager.className="library-controls";
      const previous=document.createElement("button");
      previous.type="button";previous.textContent="前へ";previous.disabled=offset===0;
      previous.addEventListener("click",function(){
        showEngagementHistory(Math.max(0,offset-50),panel);
      });
      const next=document.createElement("button");
      next.type="button";next.textContent="次へ";
      next.disabled=offset+data.items.length>=data.total;
      next.addEventListener("click",function(){showEngagementHistory(offset+50,panel);});
      const close=document.createElement("button");
      close.type="button";close.textContent="閉じる";
      close.addEventListener("click",function(){panel.remove();});
      pager.append(previous,next,close);panel.appendChild(pager);
      if(oldPanel)oldPanel.replaceWith(panel);else messages.appendChild(panel);
      messages.scrollTop=messages.scrollHeight;
    }catch(error){
      display("交流履歴を読み込めませんでした。外部操作は行っていません。","system");
    }
  }
  function renderPlan(turn){
    for(const old of messages.querySelectorAll(".assistant-choices"))old.remove();
    if(turn?.state!=="input_required"||!Array.isArray(turn.choices)||typeof turn.request_id!=="string")return;
    const panel=document.createElement("div");panel.className="assistant-choices draft-actions";panel.setAttribute("role","group");panel.setAttribute("aria-label","AIへの回答");
    for(const item of turn.choices.slice(0,12)){
      if(typeof item?.label!=="string"||typeof item?.message!=="string"||!item.message||item.message.length>200)continue;
      const button=document.createElement("button");button.type="button";button.textContent=item.label;
      button.addEventListener("click",()=>{if(pending!==turn.request_id||assistantBusy||sending)return;post({message:item.message,request_id:turn.request_id});});panel.appendChild(button);
    }
    if(panel.children.length)messages.appendChild(panel);
  }
  let patrolTimer=null, followWaitTimer=null;
  let patrolActive=false;
  let conversationContext=null;
  function cancelPatrolTimer(){
    if(patrolTimer!==null){clearTimeout(patrolTimer);patrolTimer=null;}
  }
  function queueContinuation(id,kind,seconds){
    const run=()=>{
      patrolTimer=null;
      if(pending!==id||pendingState!==kind)return;
      if(assistantBusy||sending){patrolTimer=setTimeout(run,1100);return;}
      post(kind==="confirmation_required"?{confirm:true,request_id:id}:{message:"続ける",request_id:id});
    };
    patrolTimer=setTimeout(run,seconds*1000+100);
  }
  // The direct read UI owns its own continuation ID and timer. It can
  // operate while a separate AI conversation is waiting for input.
  let directBusy=false,directPending=null,directTimer=null,directRetry=null,directDelayUntil=0,directState=null,directPatrol=false,directContext=null;
  const directStatus=document.getElementById("direct-patrol-status");
  const directStop=document.getElementById("direct-patrol-stop");
  const directContinue=document.getElementById("direct-patrol-continue");
  const directAll=document.getElementById("direct-patrol-all");
  const directStartButtons=[directAll,document.getElementById("direct-patrol-one"),document.getElementById("direct-patrol-followers"),document.getElementById("direct-patrol-following")];
  function directClearTimer(){
    if(directTimer!==null){clearTimeout(directTimer);directTimer=null;}
    directDelayUntil=0;
  }
  function directControls(){
    directStartButtons.forEach(button=>button.disabled=directBusy||Boolean(directPending||directRetry));
    directStop.disabled=directBusy||!Boolean(directPending||directRetry);
    directContinue.disabled=directBusy||Date.now()<directDelayUntil||Boolean(directPending&&!directPatrol);
    const locked=directBusy||Boolean(directPending||directRetry);
    document.getElementById("dashboard-run").disabled=locked;
    for(const el of document.querySelectorAll("#dashboard-form input,#dashboard-form textarea,#dashboard-form select,#dashboard-form button:not(#dashboard-run),#dashboard-area,#dashboard-action"))el.disabled=locked;
    document.querySelectorAll("#dashboard-category-cards button").forEach(el=>el.disabled=locked);
    document.getElementById("dashboard-confirm-bar").hidden=directState!=="confirmation_required"&&!Boolean(directPending&&!directPatrol);
    document.getElementById("dashboard-confirm").disabled=directBusy||directState!=="confirmation_required"||Date.now()<directDelayUntil;
    document.getElementById("dashboard-resume").hidden=!(directPending&&!directPatrol&&directState==="input_required");
    document.getElementById("dashboard-resume").disabled=directBusy||Date.now()<directDelayUntil;
    document.getElementById("dashboard-pending-link").hidden=!Boolean(directPending||directRetry);
  }
  function directRequest(action,fields={},id=null){
    const payload={catalog_action:action,catalog_payload:fields};
    if(id)payload.request_id=id;
    return payload;
  }
  function directResume(){
    if(directPending&&directPatrol)return directRequest("discovery.continue_patrol",{},directPending);
    if(directRetry)return directRetry;
    return directRequest("discovery.registered_patrol");
  }
  function directSchedule(payload,seconds){
    directClearTimer();
    directDelayUntil=Date.now()+seconds*1000;
    directTimer=setTimeout(()=>{directTimer=null;directDelayUntil=0;runDirect(payload);},seconds*1000+150);
  }
  async function runDirect(payload){
    if(directBusy)return;
    if(directPending&&payload.request_id!==directPending&&!payload.abort){
      feedback.textContent="進行中の操作を確認・継続するか中断してください。";return;
    }
    if(Date.now()<directDelayUntil&&!payload.abort)return;
    directClearTimer();directBusy=true;directControls();
    directStatus.textContent="操作の実行結果を確認しています…";
    document.getElementById("dashboard-feedback").textContent=directStatus.textContent;
    let sent=payload,lastTurn=null;
    try{
      while(true){
        const response=await fetch("/assistant",{method:"POST",credentials:"same-origin",
          headers:{"Content-Type":"application/json"},body:JSON.stringify({...sent,dashboard:true})});
        if(!response.ok)throw new Error("direct_patrol_http");
        const turn=await response.json();lastTurn=turn;
        directStatus.textContent=turn.text||"操作結果を確認できません。";
        document.getElementById("dashboard-feedback").textContent=directStatus.textContent;
        const before=messages;
        messages=dashboardResults;
        try{
          if(Array.isArray(turn.views)&&turn.views.length)turn.views.forEach(renderView);
          else if(turn.view)renderView(turn.view);
          if(Array.isArray(turn.registered_tags))renderDashboardTags(turn.registered_tags);
          if(typeof turn.bulk_follow_finished_target==="string")removeFollowTarget(turn.bulk_follow_finished_target);
        }finally{messages=before;}
        directContext=typeof turn.context_id==="string"?turn.context_id:directContext;
        directState=turn.state;
        directPatrol=turn.patrol_active===true;
        directPending=(turn.state==="input_required"||turn.state==="confirmation_required")&&typeof turn.request_id==="string"?turn.request_id:null;
        directRetry=null;
        const delay=turn.patrol_resume_after_seconds;
        if(directPending&&directPatrol&&Number.isInteger(delay)&&delay>=1&&delay<=86400){
          directSchedule(directResume(),delay);break;
        }
        if(directPending&&directPatrol&&turn.continue_patrol===true){sent=directResume();continue;}
        if(directPending&&turn.state==="input_required"&&(turn.continue_follow_batch===true||turn.plan_resume_after_seconds||turn.follow_resume_after_seconds)){
          const next=directRequest("dashboard.continue",{},directPending);
          const wait=turn.plan_resume_after_seconds||turn.follow_resume_after_seconds;
          if(Number.isInteger(wait)&&wait>=1&&wait<=86400){directSchedule(next,wait);break;}
          if(turn.continue_follow_batch===true){sent=next;continue;}
        }
        if(directPending&&turn.state==="confirmation_required"&&Number.isInteger(turn.retry_after_seconds)&&turn.retry_after_seconds>=1){
          directDelayUntil=Date.now()+turn.retry_after_seconds*1000;
          directTimer=setTimeout(()=>{directTimer=null;directDelayUntil=0;directControls();},turn.retry_after_seconds*1000+150);
        }
        if(sent.catalog_action==="discovery.direct_scan"&&turn.preflight_retry===true&&Number.isInteger(turn.retry_after_seconds)&&turn.retry_after_seconds>=1&&turn.retry_after_seconds<=86400){
          directRetry=sent;
          directStatus.textContent+="（"+turn.retry_after_seconds+"秒後に自動再開）";
          directSchedule(sent,turn.retry_after_seconds);
        }
        // Never automatically confirm or retry an uncertain remote effect.
        break;
      }
      if(lastTurn?.state==="completed")refreshAdmin();
      return lastTurn;
    }catch(error){
      directStatus.textContent="巡回結果を確認できません。未確認の送信は再送せず、続きから再開で保存済み巡回を確認してください。";
      document.getElementById("dashboard-feedback").textContent=directStatus.textContent;
      directPending=null;directRetry=null;directState=null;
    }finally{directBusy=false;directControls();}
  }
  directAll.addEventListener("click",()=>runDirect(directResume()));
  directContinue.addEventListener("click",()=>runDirect(directResume()));
  directStop.addEventListener("click",()=>{
    if(directRetry&&!directPending){directClearTimer();directRetry=null;directStatus.textContent="未送信の巡回を中断しました。";directControls();return;}
    if(directPending)runDirect({abort:true,request_id:directPending});
  });
  function directScan(target,refresh=true){
    if(directBusy||directPending||directRetry){directStatus.textContent="直接巡回が進行中です。完了または中断後に別の対象を選択してください。";feedback.textContent=directStatus.textContent;return;}
    runDirect(directRequest("discovery.direct_scan",{target,refresh}));
  }
  document.getElementById("direct-patrol-followers").addEventListener("click",()=>directScan("followers"));
  document.getElementById("direct-patrol-following").addEventListener("click",()=>directScan("following"));
  document.getElementById("direct-patrol-one").addEventListener("click",()=>{
    const tag=document.getElementById("direct-patrol-tag").value.trim().replace(/^#|^tag:/,"");
    if(!tag){directStatus.textContent="巡回するタグ名を入力してください。";return;}
    directScan("tag:"+tag);
  });
  document.getElementById("dashboard-confirm").addEventListener("click",()=>{if(directPending&&directState==="confirmation_required")runDirect({confirm:true,request_id:directPending});});
  document.getElementById("dashboard-cancel").addEventListener("click",()=>{if(directPending)runDirect({abort:true,request_id:directPending});});
  document.getElementById("dashboard-resume").addEventListener("click",()=>{if(directPending&&!directPatrol&&directState==="input_required")runDirect(directRequest("dashboard.continue",{},directPending));});
  document.getElementById("dashboard-pending-link").addEventListener("click",()=>{if(aiOpen)setAiOpen(false);adminNavigate("operations");});
  let dashboardSchema=null;
  const areaSelect=document.getElementById("dashboard-area"),actionSelect=document.getElementById("dashboard-action"),fieldArea=document.getElementById("dashboard-fields");
  const feedback=document.getElementById("dashboard-feedback");
  function dashboardOption(value,name){const o=document.createElement("option");o.value=value;o.textContent=name;return o;}
  function dashboardAction(){return dashboardSchema?.actions.find(a=>a.id===actionSelect.value);}
  function dashboardFields(prefill={}){
    const action=dashboardAction();fieldArea.replaceChildren();if(!action)return;
    for(const field of action.fields){
      const label=document.createElement("label");label.className="dashboard-field";label.textContent=field.label+(field.required?"（必須）":"（任意）");
      let input;
      const choices={mode:[["登録","登録"],["解除","解除"]],period:[["today","今日"],["week","今週"],["month","今月"]],rights:[["","選択"],["承諾","保存権利を確認済み"]],entry_mode:[["","従来条件"],["existing","既存会員も対象"],["new_join","新規参加"],["channels","Tumblr・Telegramの条件別"]],result_mode:[["","既定"],["self_check","自分で結果確認"],["notify","通知"]],channel_draw_mode:[["","既定"],["exclusive","独立3区分"],["channel_bonus","2枠＋両方応募特典"]]};
      if(choices[field.id]){
        input=document.createElement("select");choices[field.id].forEach(([v,n])=>input.appendChild(dashboardOption(v,n)));
      }else{
        input=document.createElement(["text","expected_text","comment","post_spec","target","filter_values"].includes(field.id)?"textarea":"input");
        if(input.tagName==="TEXTAREA")input.rows=field.id==="text"||field.id==="post_spec"?4:2;
        else if(["winners","claim_seconds","threshold","media_index","offset","limit","page","size","mute_seconds"].includes(field.id)){input.type="number";input.step="1";input.min=["offset","mute_seconds"].includes(field.id)?"0":"1";}
        else input.type="text";
      }
      input.name=field.id;input.value=prefill[field.id]??(field.id==="campaign_id"&&action.id!=="campaign.01"&&action.id!=="referral.04"?adminSelect.value:"");
      input.required=field.required&&!["winners","channel_counts"].includes(field.id);
      if(field.help){const help=document.createElement("small");help.textContent=field.help;label.appendChild(help);}
      label.appendChild(input);fieldArea.appendChild(label);
      if(action.id==="publisher.04"&&field.id==="attachment_ids"){
        const upload=document.createElement("input");upload.type="file";upload.multiple=true;upload.accept="image/png,image/jpeg,image/gif,image/webp,video/mp4,audio/mpeg";upload.setAttribute("aria-label","添付ファイルを選択");label.append(upload);
        const status=adminElement("small","最大5件。保存後、既存の添付処理で下書きへ登録します。");label.append(status);
        const save=adminButton(label,"選択ファイルを保存",async()=>{
          if(directBusy||directPending||directRetry)return;
          const files=Array.from(upload.files||[]);
          if(!files.length||files.length>5){status.textContent="1〜5件を選択してください。";return;}
          save.disabled=true;upload.disabled=true;
          try{
            const ids=[];for(const file of files){const record=await uploadAttachment(file);if(!/^[0-9a-f]{32}$/.test(record.id))throw Error("attachment_unverified");ids.push(record.id);}
            input.value=ids.join(",");const jobs=fieldArea.querySelector("[name=media_job_ids]");if(jobs&&!jobs.value)jobs.value="なし";
            status.textContent=ids.length+"件の保存IDを確認しました。下書きへの添付はまだ実行していません。";
          }catch(error){status.textContent="ファイル保存結果を確認できません。下書きへの添付は行っていません。";}
          finally{save.disabled=false;upload.disabled=false;}
        });
      }
      if(action.id==="publisher.04"&&field.id==="media_job_ids"){
        const picker=adminButton(label,"保存済みメディアから選択",async()=>{
          picker.disabled=true;try{
            const data=await libraryRequest("/media/jobs?offset=0&limit=100");if(data.verified!==true||!Array.isArray(data.jobs))throw Error("media_jobs");
            const menu=document.createElement("select");menu.multiple=true;menu.size=5;menu.setAttribute("aria-label","保存済みメディアを選択");for(const item of data.jobs.filter(v=>v.state==="completed"))menu.append(dashboardOption(item.id,item.output_name||item.id));menu.addEventListener("change",()=>{const ids=Array.from(menu.selectedOptions,o=>o.value);input.value=ids.length?ids.join(","):"なし";const attachments=fieldArea.querySelector("[name=attachment_ids]");if(attachments&&!attachments.value)attachments.value="なし";});label.append(menu);picker.remove();
          }catch(error){feedback.textContent="保存メディア一覧を取得できません。ID指定は利用できます。";}finally{picker.disabled=false;}
        });
      }
      if(field.id==="draft_id"||field.id==="source_draft_id"){
        const picker=adminButton(label,"保存済み下書きから選択",async()=>{
          picker.disabled=true;try{const data=await draftRequest("/drafts?offset=0&limit=100","GET");if(!Array.isArray(data.drafts))throw Error("drafts");const menu=document.createElement("select");menu.setAttribute("aria-label","下書きを選択");menu.append(dashboardOption("","選択してください"));for(const d of data.drafts)menu.append(dashboardOption(d.id,(d.text||"").slice(0,75)+"（"+d.id+"）"));menu.addEventListener("change",()=>{if(menu.value){input.value=menu.value;const original=fieldArea.querySelector("[name=expected_text]"),body=fieldArea.querySelector("[name=text]");const selected=data.drafts.find(d=>d.id===menu.value);if(selected&&original){original.value=selected.text;if(body)body.value=selected.text;}}});label.append(menu);picker.remove();}catch(error){feedback.textContent="下書き一覧を取得できません。ID指定は利用できます。";}finally{picker.disabled=false;}
        });
      }
    }
    const entry=fieldArea.querySelector("[name=entry_mode]");
    if(entry){const update=()=>{const multi=entry.value==="channels";for(const key of ["channel_counts","winners"]){const el=fieldArea.querySelector("[name="+key+"]");if(el){el.required=key==="channel_counts"?multi:!multi;el.closest("label").classList.toggle("conditional-required",el.required);}}};entry.addEventListener("change",update);update();}
  }
  function dashboardActions(prefill={}){
    actionSelect.replaceChildren();for(const a of dashboardSchema?.actions||[])if(a.domain===areaSelect.value)actionSelect.appendChild(dashboardOption(a.id,a.name));
    dashboardFields(prefill);
  }
  async function loadDashboardSchema(){
    if(dashboardSchema)return dashboardSchema;
    const response=await fetch("/dashboard/operations",{credentials:"same-origin"});
    if(!response.ok)throw new Error("dashboard_schema");
    const data=await response.json();
    if(!Array.isArray(data.areas)||!Array.isArray(data.actions))throw new Error("dashboard_schema");
    dashboardSchema=data;
    areaSelect.replaceChildren();data.areas.forEach(a=>areaSelect.appendChild(dashboardOption(a.id,a.name)));
    areaSelect.value="discovery";dashboardActions();
    const cards=document.getElementById("dashboard-category-cards");cards.replaceChildren();
    for(const area of data.areas){const b=adminButton(cards,area.name,()=>{areaSelect.value=area.id;dashboardActions();});b.prepend(adminIcon(({discovery:"search",publisher:"edit",campaign:"gift",media:"image",engagement:"users",account:"settings",library:"file",referral:"send",analytics:"chart",official:"settings"})[area.id]||"file"));}
    return data;
  }
  areaSelect.addEventListener("change",()=>dashboardActions());
  actionSelect.addEventListener("change",()=>dashboardFields());
  async function openDashboardAction(id,fields={}){
    if(aiOpen)setAiOpen(false);
    adminNavigate("operations");
    try{
      await loadDashboardSchema();
      const action=dashboardSchema.actions.find(a=>a.id===id||a.name===id);
      if(!action){feedback.textContent="この操作の直接入力項目を確認できません。機能一覧から選択してください。";return;}
      areaSelect.value=action.domain;dashboardActions();actionSelect.value=action.id;dashboardFields(fields);
      scrollWorkspaceTo(document.getElementById("dashboard-tools"));
      directControls();
      if(!action.fields.length&&!directPending&&!directRetry&&action.id!=="account.02"&&action.id!=="account.03"&&action.id!=="account.06")runDirect(directRequest("dashboard.execute",{action:action.id,fields:{}}));
    }catch(error){feedback.textContent="操作一覧を取得できません。";}
  }
  document.getElementById("dashboard-form").addEventListener("submit",event=>{
    event.preventDefault();const action=dashboardAction();if(!action||directBusy||directPending||directRetry)return;
    if(action.id==="account.02"||action.id==="account.03"){connect.click();return;}
    if(action.id==="account.06"){disconnectTumblr();return;}
    const fields=Object.fromEntries([...new FormData(event.currentTarget)].filter(([,v])=>v!==""));
    runDirect(directRequest("dashboard.execute",{action:action.id,fields}));
  });
  let tagRequestBusy=false;
  async function dashboardTagRequest(fields=null){
    if(tagRequestBusy)return;
    tagRequestBusy=true;
    const status=document.getElementById("dashboard-feedback");
    try{
      if(fields){
        const changed=await fetch("/assistant",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({...directRequest("dashboard.execute",{action:"discovery.06",fields}),dashboard:true})});
        if(!changed.ok)throw Error("tag_update");
        const result=await changed.json();
        if(result.state!=="completed")throw Error("tag_unverified");
      }
      const response=await fetch("/assistant",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({...directRequest("dashboard.registered_tags"),dashboard:true})});
      if(!response.ok)throw Error("tag_list");
      const data=await response.json();
      if(data.state!=="completed"||!Array.isArray(data.registered_tags))throw Error("tag_unverified");
      renderDashboardTags(data.registered_tags);
      status.textContent=fields?"登録タグを更新し、一覧を再取得しました。":data.text;
    }catch(error){status.textContent="登録タグの操作を確認できません。再取得してください。";}
    finally{tagRequestBusy=false;}
  }
  function renderDashboardTags(tags){
    const section=document.createElement("section");section.className="admin-card";
    section.appendChild(adminElement("h3","登録タグ "+tags.length+"件"));
    const input=document.createElement("textarea");input.rows=3;input.placeholder="1行1タグ";section.appendChild(input);
    adminButton(section,"タグを追加",()=>{if(input.value.trim())dashboardTagRequest({target:input.value.trim().split(/\n/).filter(Boolean).map(x=>x.startsWith("#")?x:"#"+x).join("\n"),mode:"登録"});});
    for(const tag of tags){
      const row=document.createElement("div");row.className="library-controls";row.appendChild(adminElement("span","#"+tag));
      adminButton(row,"削除",()=>dashboardTagRequest({target:"#"+tag,mode:"解除"}));
      section.appendChild(row);
    }
    dashboardResults.querySelectorAll("[data-dashboard-tags]").forEach(x=>x.remove());
    section.dataset.dashboardTags="true";dashboardResults.appendChild(section);
  }
  document.getElementById("dashboard-tags").addEventListener("click",()=>dashboardTagRequest());
  document.getElementById("dashboard-library").addEventListener("click",()=>openDashboardAction("library.01"));
  document.getElementById("dashboard-drafts").addEventListener("click",()=>{setTools(true);refreshDrafts();});
  function dashboardPublishedEdit(draft){
    dashboardResults.querySelectorAll("[data-dashboard-revision]").forEach(x=>x.remove());
    const panel=document.createElement("section");panel.className="admin-card";panel.dataset.dashboardRevision="true";
    panel.appendChild(adminElement("h3","公開済み投稿の修正"));
    const area=document.createElement("textarea");area.rows=5;area.value=draft.current_text||draft.text;panel.appendChild(area);
    const upload=document.createElement("input");upload.type="file";upload.accept="image/*";upload.multiple=true;panel.appendChild(upload);
    const note=adminElement("p","添付を選ばなければ既存メディアを保持します。保存後に公開内容を確認します。");panel.appendChild(note);
    let revision=null,revisionText=null;
    adminButton(panel,"修正案を保存して確認",async()=>{
      if(directBusy||directPending||!area.value.trim())return;
      const btn=panel.querySelector("button");btn.disabled=true;
      try{
        const value=area.value.trim();
        if(upload.files.length>5)throw Error("画像は5件までです。");
        if(!revision){
          const saved=await draftRequest("/drafts","POST",{text:value});
          if(!/^[0-9a-f]{32}$/.test(saved.id))throw Error("修正案の保存を確認できません。");
          revision=saved.id;revisionText=saved.text;
        }else if(revisionText!==value){
          const saved=await draftRequest("/drafts/"+revision,"PUT",{text:value,expected_text:revisionText});
          if(saved.id!==revision)throw Error("修正案の更新を確認できません。");
          revisionText=saved.text;
        }
        if(upload.files.length){
          const ids=[];for(const file of upload.files){const record=await uploadAttachment(file);ids.push(record.id);}
          const bound=await draftRequest("/catalog-operations","POST",{action:"publisher.04",draft_id:revision,attachment_ids:ids,media_job_ids:[]});
          if(bound.verified!==true||bound.draft_id!==revision)throw Error("添付を確認できません。");
        }
        await runDirect({selected_action:"tumblr.edit_post",selected_target:draft.id+":"+revision});
      }catch(error){note.textContent=error.message||"修正案を確認できません。";}
      finally{btn.disabled=false;}
    });
    dashboardResults.appendChild(panel);panel.scrollIntoView({block:"nearest"});
  }

  function showAssist(turn){
    const open=Boolean(turn&&turn.recovery);
    assist.hidden=!open;
    confirm.hidden=!(turn&&turn.state==="confirmation_required"&&turn.request_id);
    if(followWaitTimer!==null){clearTimeout(followWaitTimer);followWaitTimer=null;}
    confirm.disabled=false;
    const seconds=turn?.retry_after_seconds;
    if(!confirm.hidden&&Number.isInteger(seconds)&&seconds>=1&&seconds<=60){
      const id=turn.request_id;
      confirm.disabled=true;
      followWaitTimer=setTimeout(()=>{
        followWaitTimer=null;
        if(pending===id&&pendingState==="confirmation_required")confirm.disabled=false;
      },seconds*1000+100);
    }
  }
  // Bounded, task-specific predictions from the existing 79-operation vocabulary.
  // Link clicks enter the same conversation parser; no speculative AI request or mutation.
  const followNames={
    account:["接続状態を見る","接続を開始","再認証する","操作権限を見る","設定を確認する","接続を解除する"],
    discovery:["新着を巡回","フォロワーを確認","フォロー先を巡回","新しいブログを探す","タグから探す","対象を登録・解除","差分を見る"],
    library:["投稿一覧を見る","画像・動画を開く","既読にする","お気に入りに登録","あとで見るに登録","前回の続きから見る","検索する","登録を解除"],
    media:["保存候補を見る","動画をMP4で保存","画像を保存","保存状況を見る","保存失敗を再試行","保存済みを探す","容量を確認"],
    engagement:["スキを付ける","リブログ下書きを作る","リブログする","フォロー候補を見る","フォローする","交流履歴を見る","操作を取り消す"],
    publisher:["投稿文をゼロから作る","元文を手直しする","過去文から作り直す","画像・動画を添付","タグを提案","プレビューする","今すぐ投稿","予約投稿","予約を変更","投稿を編集","投稿を削除","投稿結果を見る"],
    campaign:["新規企画を作る","企画文を作る","応募条件を設定","応募状況を見る","重複・無効候補を見る","応募締切を変更","抽選を実行","結果確認の案内を送る","期限切れを確認","期限切れを処理する","企画を終了","企画結果を見る"],
    referral:["紹介リンクを発行","ワンタッチ共有文を作る","リンクを共有","紹介キャンペーンを設定","紹介成立を確認","段階特典を設定","特典達成を確認","付与履歴を見る","紹介リンクを停止"],
    analytics:["今日の集計","今週の集計","今月の集計","期間比較","フォロワー推移","投稿別反応","キャンペーン成果","紹介成果","Telegram流入経路","未分類流入を見る","レポートを出す"]
  };
  const followOrder={
    account:[[4,5],[1,4],[1,4],[1,5],[1,3],[1,2]],
    discovery:[[7,"library.01","engagement.04"],[3,"engagement.04"],[7,"library.01"],[5,"engagement.04"],[7,"library.01"],[1,7],[1,"library.01"]],
    library:[[7,6,"media.01"],[4,5,"media.04"],[1,6],[1,7],[1,6],[4,5,"media.04"],[1,6,"media.01"],[1,7]],
    media:[[4,7,"library.01"],[4,7],[4,7],[6,7],[4,7],[4,7],[4,1]],
    engagement:[[6,4],[ "publisher.06","publisher.07",6],[6,"publisher.12"],[5,6],[6,4],[7,4],[6,4]],
    publisher:[[6,4,5],[6,5],[6,4],[6,5],[6,4],[7,8,2],[12,10],[9,12],[12,6],[12,6],[12,1],[10,1]],
    campaign:[[3,2,4],[4,3],[2,4],[5,12,7],[4,12],[4,2],[8,12],[12,9],[10,12],[8,12],[12,"analytics.07"],["analytics.07",4]],
    referral:[[2,3,7],[3,7],[5,7],[6,1],[7,8],[1,7],[8,"analytics.08"],[7,"analytics.08"],[8,7]],
    analytics:[[2,4,11],[3,4,11],[4,5,11],[5,11],[4,6,11],[4,11],[9,11],[9,11],[10,8,11],[9,11],[1,4]]
  };
  const followAliases={"tumblr.discover":"discovery.05","tumblr.list_posts":"publisher.12","tumblr.publish_draft":"publisher.07",
    "tumblr.edit_post":"publisher.10","tumblr.delete_post":"publisher.11","tumblr.reconcile_post":"publisher.12",
    "telegram.publish_announcement":"campaign.02","telegram.check_membership":"referral.05",
    "analytics.get_summary":"analytics.01","engagement.like":"engagement.01","engagement.reblog":"engagement.03","engagement.follow":"engagement.05"};
  function renderFollowups(turn){
    for(const old of messages.querySelectorAll(".next-actions"))old.remove();
    if(!turn||turn.state!=="completed")return;
    const action=turn.next_action_id||followAliases[turn.action]||turn.action||"";
    const [domain,num]=action.split(".");
    const choices=followOrder[domain]?.[Number(num)-1];
    if(!choices)return;
    const ctx=turn.next_context||{};
    const campaignBound=typeof ctx.campaign_id==="string"&&/^[A-Za-z0-9_.:\-]{1,150}$/.test(ctx.campaign_id);
    const options=choices.slice();
    if(domain==="campaign"&&campaignBound&&["01","02","03","04","12"].includes(num))options.push("referral.01","referral.07","referral.08");
    const nav=document.createElement("nav");nav.className="next-actions";
    nav.setAttribute("aria-label","次に何をしますか？");
    const heading=document.createElement("strong");heading.textContent="次に何をしますか？";nav.appendChild(heading);
    for(const option of options){
      const id=typeof option==="number"?domain+"."+String(option).padStart(2,"0"):option;
      const [area,n]=id.split(".");
      if((area==="referral"||id==="analytics.08")&&!campaignBound)continue;
      if(id==="referral.04")continue; // existing campaign settings are the only setup entry
      const rawLabel=followNames[area]?.[Number(n)-1];
      if(!rawLabel)continue;
      const label=area==="referral"?"企画の"+rawLabel:rawLabel;
      let command=rawLabel;
      const append=(key,caption)=>{
        if(typeof ctx[key]==="string"&&/^[A-Za-z0-9_.:\-]{1,150}$/.test(ctx[key]))command+="\n"+caption+": "+ctx[key];
      };
      if((area==="campaign"&&n!=="01")||(area==="referral"&&n!=="04")||(area==="analytics"&&["07","08"].includes(n)))append("campaign_id","企画ID");
      if(area==="publisher"&&["02","03","04","05","06","07","08"].includes(n))append("draft_id","下書きID");
      if((area==="library"&&["02","03","04","05","08"].includes(n))||(area==="media"&&n==="06")||(area==="analytics"&&n==="06"))append("candidate_id","候補ID");
      if(area==="referral"&&["01","02","09"].includes(n))append("referrer_id","紹介者");
      if(area==="analytics"&&["04","11"].includes(n)&&["today","week","month"].includes(ctx.period))append("period","期間");
      if(area==="publisher"&&n==="09")append("schedule_id","予約ID");
      if(area==="publisher"&&n==="12"&&typeof ctx.draft_id==="string")append("draft_id","対象");
      if(area==="discovery"&&["01","07"].includes(n)&&typeof ctx.target==="string"&&ctx.target.length<=72&&ctx.target.length>0&&!/[\x00-\x1f\x7f]/.test(ctx.target))command+="\n対象: "+ctx.target;
      const link=document.createElement("a");link.href="#";link.textContent=label;
      link.addEventListener("click",event=>{
        event.preventDefault();
        post({message:command},false,true);
      });
      nav.appendChild(link);
    }
    if(nav.children.length>1)messages.appendChild(nav);
  }
  const resumeKey="tgtumbler-read-snapshot-v1";
  function rememberSnapshot(turn){
    try{
      if(turn.state==="aborted")sessionStorage.removeItem(resumeKey);
      else if(typeof turn.resume_snapshot==="string"&&/^[0-9a-f]{32}$/.test(turn.resume_snapshot))sessionStorage.setItem(resumeKey,turn.resume_snapshot);
    }catch(error){/* Browser storage is optional, never needed for execution. */}
  }
  function offerSnapshotRestore(){
    let token;
    try{token=sessionStorage.getItem(resumeKey);}catch(error){return;}
    if(!/^[0-9a-f]{32}$/.test(token||""))return;
    const card=document.createElement("div");
    card.className="assistant-card";
    const button=document.createElement("button");
    button.type="button";button.textContent="前回の取得結果を復元";
    button.addEventListener("click",async()=>{
      if(assistantBusy||pending){display("現在の操作を終了してから読取結果を復元してください。","system");return;}
      button.disabled=true;
      try{await runDirect({resume_snapshot:token});}finally{card.remove();}
    });
    card.appendChild(button);messages.appendChild(card);
  }
  const planResumeKey="tgtumbler-plan-checkpoint-v1";
  function rememberPlan(turn){
    try{
      if(turn.durable_patrol)return; // Owner-scoped server index, no browser credential storage.
      if(turn.state==="aborted"&&turn.resume_plan)sessionStorage.removeItem(planResumeKey);
      else if(typeof turn.resume_plan==="string"&&/^[0-9a-f]{32}$/.test(turn.resume_plan))sessionStorage.setItem(planResumeKey,turn.resume_plan);
    }catch(error){/* Optional opaque reference only. */}
  }
  async function offerPlanRestore(){
    let token,jobs=[];
    try{token=sessionStorage.getItem(planResumeKey);}catch(error){/* optional */}
    try{
      const response=await fetch("/assistant/pending-patrol",{credentials:"same-origin"});
      if(response.ok){const state=await response.json();
        if(Array.isArray(state.jobs))jobs=state.jobs;
        else if(state.available===true)jobs=[{resume_plan:state.resume_plan,status:"reading"}];
      }
    }catch(error){/* existing session restore remains available */}
    if(token&&!jobs.some(job=>job?.resume_plan===token))jobs.push({resume_plan:token,status:"plan"});
    const labels={reading:"巡回中",review:"対象確認待ち",finished:"取得済み",cancelled:"中断済み",plan:"保存済み計画"};
    for(const job of jobs){
      const ref=job?.resume_plan;
      if(!/^[0-9a-f]{32}$/.test(ref||""))continue;
      const card=document.createElement("div");card.className="assistant-card";
      const button=document.createElement("button");button.type="button";
      button.textContent=(labels[job.status]||"保存済み計画")+"：実行計画を復元"+
        (Number.isInteger(job.remaining_tags)?"（未巡回 "+job.remaining_tags+"件）":"");
      button.addEventListener("click",async()=>{
        if(assistantBusy||pending){display("進行中の会話を終了してから計画を復元してください。","system");return;}
        button.disabled=true;
        try{await runDirect({resume_plan:ref});}finally{card.remove();}
      });
      card.appendChild(button);dashboardResults.appendChild(card);
    }
  }
  function secureInviteInput(direct=false){
    const destination=direct?dashboardResults:aiMessages;
    const existing=destination.querySelector("[data-secure-invite]");
    if(existing)existing.remove();
    const panel=document.createElement("section");panel.className="assistant-card";panel.dataset.secureInvite="true";
    const heading=document.createElement("strong");heading.textContent="招待コードでコミュニティに参加";panel.appendChild(heading);
    const targetLabel=document.createElement("label");targetLabel.textContent="コミュニティ名またはUUID";
    const target=document.createElement("input");target.type="text";target.maxLength=102;target.required=true;target.autocomplete="off";target.setAttribute("aria-label","招待先コミュニティ名");targetLabel.appendChild(target);
    const secretLabel=document.createElement("label");secretLabel.textContent="招待コード";
    const secret=document.createElement("input");secret.type="password";secret.maxLength=200;secret.required=true;secret.autocomplete="off";secret.setAttribute("aria-label","招待コード");secretLabel.appendChild(secret);
    panel.append(targetLabel,secretLabel);
    const submit=document.createElement("button");submit.type="button";submit.textContent="参加内容を確認";
    const cancel=document.createElement("button");cancel.type="button";cancel.textContent="入力を中止";
    submit.addEventListener("click",async()=>{
      if(direct?(directBusy||directPending||directRetry):(assistantBusy||sending||pending)){display("進行中の操作を終了してから指定してください。","system");return;}
      const name=target.value.trim();const code=secret.value.trim();
      if(!/^(?:[A-Za-z0-9][A-Za-z0-9_-]{0,99}|t:[A-Za-z0-9_-]{1,100})$/.test(name)||!/^[A-Za-z0-9_-]{1,200}$/.test(code)){
        display("コミュニティ名または招待コードを確認してください。","system");return;
      }
      secret.value="";panel.remove();
      const payload={catalog_action:"tumblr_api.community_join",catalog_payload:{target:name,invite_hash:code}};
      if(direct)await runDirect(payload);else await post(payload,false,true);
    });
    cancel.addEventListener("click",()=>{secret.value="";panel.remove();});
    panel.append(submit,cancel);destination.appendChild(panel);
    destination.scrollTop=destination.scrollHeight;panel.scrollIntoView({block:"nearest"});
  }
  function apply(turn){
    rememberPlan(turn);
    rememberSnapshot(turn);
    const previousScroll=messages.scrollTop;
    const atBottom=messages.scrollHeight-(messages.clientHeight||0)-previousScroll<=100;
    if(typeof turn.bulk_follow_finished_target==="string")removeFollowTarget(turn.bulk_follow_finished_target);
    let summary=turn.text||"応答を表示できません。実行していません。";
    // A full draft is rendered in its own card, not duplicated in the chat bubble.
    for(const view of (Array.isArray(turn.views)&&turn.views.length?turn.views:[turn.view])){
      if(view?.kind!=="draft_cards"||!Array.isArray(view.cards))continue;
      for(const card of view.cards){const body=card?.data?.text;
        if(card?.data?.verified===true&&typeof body==="string"&&body.length&&/^[0-9a-f]{32}$/.test(card.data.draft_id))summary=summary.replace(body,"（下の全文カードを参照）");}
    }
    display(summary,"system");
    if(Array.isArray(turn.views)&&turn.views.length)turn.views.forEach(renderView);
    else renderView(turn.view);
    renderPlan(turn);
    if(turn.secure_invite_input===true)secureInviteInput();
    if(Array.isArray(turn.execution_steps)){
      const panel=document.createElement("section");
      panel.className="assistant-card";
      panel.setAttribute("aria-label","実行計画の進捗");
      const heading=document.createElement("strong");heading.textContent="実行計画の進捗";panel.appendChild(heading);
      const labels={PLANNED:"未処理",READY:"実行準備",NEEDS_INPUT:"入力待ち",NEEDS_USER_ACTION:"確認待ち",RATE_WAIT:"API利用間隔待ち",SUCCEEDED:"完了",FAILED:"失敗",SKIPPED:"依存条件未達",UNKNOWN:"結果不明",CANCELLED:"中断"};
      for(const step of turn.execution_steps.slice(0,8)){
        if(!step||typeof step.action!=="string"||!Object.prototype.hasOwnProperty.call(labels,step.state))continue;
        const row=document.createElement("div");row.textContent=step.action+"："+labels[step.state];panel.appendChild(row);
      }
      messages.appendChild(panel);
    }
    const unverifiedEffect=turn.effect_verification==="acknowledged"||Array.isArray(turn.execution_steps)&&turn.execution_steps.some(step=>step?.state==="UNKNOWN")||typeof turn.error_code==="string";
    connection.textContent=unverifiedEffect?"外部操作：結果未確認":turn.executed?"外部操作：結果を確認":"外部接続：未実行";
    pendingState=turn.state==="input_required"||turn.state==="confirmation_required"?turn.state:null;
    tagImportPending=turn.tag_import_pending===true;
    pending=pendingState&&turn.request_id?turn.request_id:null;
    patrolActive=turn.patrol_active===true;
    conversationContext=typeof turn.context_id==="string"?turn.context_id:null;
    document.getElementById("operation-status").textContent=turn.state==="confirmation_required"?"実行確認待ち":turn.state==="input_required"?"追加入力待ち":unverifiedEffect?"結果未確認":turn.state==="completed"?"応答完了":turn.state==="aborted"?"中断": "応答を確認";
    showAssist(turn);
    renderFollowups(turn);
    messages.scrollTop=atBottom?messages.scrollHeight:previousScroll;
    if(turn.state==="completed"&&document.getElementById("admin-dashboard")?.classList?.contains("admin-dashboard"))refreshAdmin();
  }
  function canRetryInput(payload){
    return Boolean(payload&&pendingState==="input_required"&&pending&&
      payload.request_id===pending&&typeof payload.message==="string"&&
      !payload.confirm&&!payload.abort&&!payload.draft&&
      !payload.selected_action&&!payload.catalog_action);
  }
  function fail(){
    display("操作先の応答を確認できませんでした。実行結果は不明です。"+
      (canRetryInput(lastRequest)
        ?"前の回答を再送できます。"
        :"実行結果を確認できていないため、重複を避けるためにこの送信は再送しません。"),"system");
    assist.hidden=false;
    confirm.hidden=true;
    connection.textContent="外部接続：結果未確認";
    document.getElementById("operation-status").textContent="結果未確認";
  }
  async function post(payload, fromForm=false, contextual=false){
    if(!aiOpen){
      // Existing result-card buttons use their explicit targets; never send
      // a dashboard click to the free-text AI interpreter.
      if(directBusy||directPending||directRetry){feedback.textContent="進行中の直接操作を完了または中断してください。";return;}
      if(payload.resume_snapshot||payload.resume_plan)return runDirect(payload);
      if(payload.selected_action&&payload.selected_target)return runDirect(payload);
      if(payload.catalog_action)return runDirect(payload);
      if(payload.message?.startsWith("一括フォロー\n"))return runDirect(directRequest("dashboard.bulk_follow",{names:payload.message.split("\n").slice(1)},directContext));
      const single=typeof payload.message==="string"&&payload.message.match(/^([a-z0-9][a-z0-9-]{0,62})をフォローして$/);
      if(single)return runDirect(directRequest("dashboard.execute",{action:"engagement.05",fields:{target:single[1]}}));
      feedback.textContent="この操作は直接操作一覧から対象を指定してください。AIへの送信は行っていません。";
      return;
    }
    if(assistantBusy||(sending&&!fromForm)){
      display("先の操作を処理中です。今回の操作はまだ送信していません。","system");
      return;
    }
    const independentFollow=contextual&&patrolActive&&pendingState==="input_required"&&typeof payload.message==="string"&&(/^[a-z0-9][a-z0-9-]{0,62}をフォローして$/.test(payload.message)||payload.message.startsWith("一括フォロー\n"));
    const independentSelected=patrolActive&&pendingState==="input_required"&&["tumblr.discover","tumblr.list_posts","engagement.like","engagement.reblog"].includes(payload.selected_action);
    if(pending&&!fromForm&&!payload.confirm&&!payload.abort&&!payload.draft&&payload.request_id!==pending&&!independentFollow&&!independentSelected){
      display("先の操作を継続中です。回答・確認または中断を行ってから、新しい操作を開始してください。今回の操作は送信していません。","system");
      return;
    }
    if(!payload.resume_snapshot&&!payload.resume_plan&&(contextual||independentSelected||(!pending&&!payload.request_id&&!payload.draft&&!payload.abort&&!payload.confirm))){
      payload={...payload};
      if(pendingState==="input_required"&&pending)payload.request_id=pending;
      else if(conversationContext)payload.request_id=conversationContext;
    }
    if(!fromForm&&!payload.confirm&&!payload.abort&&!payload.draft){
      const label=payload.message||payload.selected_target||"";
      if(label){lastText=label;display(label,"user");}
      display("操作を受け付けました。結果を確認しています。","system");
    }
    if(!payload.draft)cancelPatrolTimer();
    assistantBusy=true;
    sendButton.disabled=true;
    const previousStatus=document.getElementById("operation-status").textContent;
    document.getElementById("operation-status").textContent="AI応答を処理中";
    let sent=JSON.parse(JSON.stringify(payload)),lastTurn=null;
    const continued=new Set();
    try{
      while(true){
    // Only an input follow-up with its original, current continuation ID
    // can be retried. A lost initial response may already have created data.
    lastRequest=canRetryInput(sent)?sent:null;
    const response=await fetch("/assistant",{
      method:"POST",
      credentials:"same-origin",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(sent)
    });
    if(!response.ok) throw new Error("http");
    const turn=await response.json();
      lastTurn=turn;
      // A completed HTTP response supersedes the previous request. Never
      // replay an answered input as the next question's answer.
      lastRequest=null;
      if((sent.draft||turn.state==="attachments_received")&&pending){
        display(turn.text||"応答を受け取りました。","system");
        // A local save or attachment acknowledgement must not reset waiting timers.
        if(patrolTimer===null&&followWaitTimer===null)showAssist({state:pendingState,request_id:pending,recovery:true});
        document.getElementById("operation-status").textContent=previousStatus;
      }else{
        apply(turn);
      }
      const followDelay=turn.follow_resume_after_seconds;
      if((turn.state==="input_required"||turn.state==="confirmation_required")&&typeof turn.request_id==="string"&&turn.request_id&&Number.isInteger(followDelay)&&followDelay>=1&&followDelay<=86400){
        const id=turn.request_id,kind=turn.state;
        document.getElementById("operation-status").textContent="フォロー実行まで："+followDelay+"秒";
        queueContinuation(id,kind,followDelay);
        break;
      }
      const planDelay=turn.plan_resume_after_seconds;
      if(turn.state==="input_required"&&typeof turn.request_id==="string"&&turn.request_id&&Number.isInteger(planDelay)&&planDelay>=1&&planDelay<=86400){
        document.getElementById("operation-status").textContent="API操作再開まで："+planDelay+"秒";
        queueContinuation(turn.request_id,"input_required",planDelay);
        break;
      }
      const delay=turn.patrol_resume_after_seconds;
      if(turn.state==="input_required"&&typeof turn.request_id==="string"&&turn.request_id&&Number.isInteger(delay)&&delay>=1&&delay<=86400){
        const id=turn.request_id;
        document.getElementById("operation-status").textContent="巡回再開まで："+delay+"秒";
        queueContinuation(id,"input_required",delay);
        break;
      }
      if((turn.continue_patrol!==true&&turn.continue_follow_batch!==true)||turn.state!=="input_required"||
         typeof turn.request_id!=="string"||!turn.request_id||continued.has(turn.request_id))break;
      continued.add(turn.request_id);
      sent={message:"続ける",request_id:turn.request_id};
      }
    return lastTurn;
    }catch(error){fail();return null;}
    finally{assistantBusy=false;if(!sending)sendButton.disabled=false;}
  }
  form.addEventListener("submit",async function(event){
    event.preventDefault();
    if(sending||assistantBusy){display("先の操作を処理中です。入力は保持しています。","system");return;}
    const mediaButton=explicitMediaPost;
    explicitMediaPost=false;
    const text=instruction.value.trim();
    const reuseMedia=!pendingFiles.length&&recentChatMedia.length&&(mediaButton||/^(?:この|その|添付した|添付の|さっきの)(?:画像|写真|動画|音声|メディア|ファイル)(?:を|で)/.test(text));
    if((mediaButton||pendingFiles.length||reuseMedia)&&pending){display("進行中の操作を終了してから添付を送信してください。入力と添付は保持しています。","system");return;}
    const longTagInput=tagImportPending||/^(?:登録タグ|タグ|Tumblrのフォロー中タグ|下記|以下|次の|これらの)/.test(text)||/^#[^\n]+を登録/.test(text);
    const maxLength=longTagInput?16064:2000;
    if(Array.from(text).length>maxLength){display("入力が長すぎます。切り捨てず、入力欄に保持しました。"+(longTagInput?"タグ一覧を分けて送信してください。":"タグ一覧の場合は「登録タグを追加」と送信してから入力してください。"),"system");return;}
    const goals=[];
    const files=pendingFiles.slice();
    if(!text&&!goals.length&&!files.length&&!mediaButton)return;
    const message=text;
    sending=true;
    sendButton.disabled=true;
    try{
      const uploaded=[];
      for(const file of files){
        let record=revisionUploads.get(file);
        if(!record){record=await uploadAttachment(file);revisionUploads.set(file,record);}
        uploaded.push(record);
      }
      if(uploaded.length)recentChatMedia=uploaded.filter(isPostMedia);
      const selectedMedia=reuseMedia?recentChatMedia:uploaded;
      if(mediaButton&&(!selectedMedia.length||selectedMedia.some(record=>!isPostMedia(record)))){
        display("投稿できる画像・動画・音声だけを選択してください。入力と添付は保持しています。","system");return;
      }
      if(message){
        const visible=message.replace(/(https?:\/\/(?:www\.)?tumblr\.com\/join\/)[^/?#\s<>]+/gi,"$1[非表示]")
          .replace(/([?&]invite_hash=)[^&#\s<>]+/gi,"$1[非表示]")
          .replace(/((?:invite_hash|招待コード|招待ハッシュ)[ \t]*[:：=][ \t]*)[^\s<>]+/gi,"$1[非表示]");
        lastText=visible;display(visible,"user");
      }
      if(uploaded.length)displayAttachments(uploaded);
      instruction.value="";
      resetDraftEdit();
      pendingFiles.splice(0,pendingFiles.length);
      refreshAttachmentList();
      // Keep the natural instruction visible; send the exact owner-selected snapshot
      // through the existing one-confirmation batch route, not a new provider action.
      const selectedFollow=/^(?:(?:選択(?:済み|中|した)|選んだ)(?:の)?(?:ブログ|候補|投稿|もの|対象)?(?:を|は)\s*(?:一括(?:で)?|まとめて)?|一括(?:で)?|まとめて)フォロ(?:ー)?(?:して(?:ください|くれ|ほしい)?|しろ|お願い(?:します)?|する)?[。！!]*$/u;
      const selectedMessage=selectedFollow.test(message)&&activeFollowSelection.size&&!uploaded.length
        ? "一括フォロー\n"+[...activeFollowSelection].join("\n") : message;
      const payload={message:selectedMessage,goals:goals,attachments:selectedMedia.map(function(item){return item.id;})};
      if(mediaButton){
        payload.media_post={caption:message,state:mediaState.value,tags:document.getElementById("chat-media-tags").value};
        if(mediaState.value==="queue"&&mediaSchedule.value){
          payload.media_post.publish_on=new Date(mediaSchedule.value).toISOString();
        }
      }
      if(pendingState==="input_required"&&pending)payload.request_id=pending;
      else if(pendingState==="confirmation_required"&&pending)payload.request_id=pending;
      else if(conversationContext)payload.request_id=conversationContext;
      const answer=await post(payload,true);
      if(answer&&answer.state==="confirmation_required"&&answer.action==="tumblr_api.post_npf_create"){
        pendingChatMedia={id:answer.request_id,records:selectedMedia.slice(),message,state:mediaState.value,tags:document.getElementById("chat-media-tags").value,schedule:mediaSchedule.value};
        recentChatMedia=[];refreshAttachmentList();
      }else if(!answer&&(files.length||reuseMedia||mediaButton)){
        instruction.value=message;
        // The uploaded references are retained, but do not automatically replay an uncertain request.
        refreshAttachmentList();
      }
      for(const file of files)revisionUploads.delete(file);
    }catch(error){
      display("添付の送信に失敗しました。選択したファイルと入力文は残しています。","system");
    }finally{
      sending=false;
      sendButton.disabled=false;
    }
  });
  document.getElementById("retry").addEventListener("click",function(){
    if(assistantBusy||sending){display("先の操作を処理中です。再送していません。","system");return;}
    if(!canRetryInput(lastRequest)){
      lastRequest=null;
      display("再送できる回答はありません。実行結果が不明な送信は、重複を避けるため再送しません。","system");
      assist.hidden=false;
      return;
    }
    post(lastRequest);
  });
  document.getElementById("draft").addEventListener("click",function(){
    post({draft:true,message:lastText});
  });
  document.getElementById("abort").addEventListener("click",async function(){
    if(assistantBusy||sending){display("送信済みの操作を処理中です。結果確認後に中断できます。","system");return;}
    const payload={abort:true};
    if(pending)payload.request_id=pending;
    const media=pendingChatMedia&&pendingChatMedia.id===payload.request_id?pendingChatMedia:null;
    const result=await post(payload);
    if(media&&result&&result.state==="aborted"){
      pendingChatMedia=null;
      recentChatMedia=media.records;
      if(!instruction.value)instruction.value=media.message;
      mediaState.value=media.state;
      document.getElementById("chat-media-tags").value=media.tags;
      mediaSchedule.value=media.schedule;
      syncMediaSchedule();refreshAttachmentList();
    }
  });
  confirm.addEventListener("click",async function(){
    if(!pending||pendingState!=="confirmation_required"||confirm.disabled||assistantBusy||sending)return;
    const id=pending;
    const result=await post({confirm:true,request_id:id});
    if(pendingChatMedia&&pendingChatMedia.id===id&&(!result||result.state!=="confirmation_required")){
      // Never automatically re-propose a potentially sent publication.
      pendingChatMedia=null;
    }
  });
  // Real app-owned drafts: server-side SQLite, not browser storage or AI.
  const draftList=document.getElementById("draft-list");
  const saveDraft=document.getElementById("save-draft");
  const showDrafts=document.getElementById("show-drafts");
  let draftBusy=false;
  let draftOffset=0;
  let editingDraftId=null;
  let editingOriginalText="";
  let editingPublishedSourceId=null;
  function resetDraftEdit(){
    editingDraftId=null;
    editingOriginalText="";
    editingPublishedSourceId=null;
    revisionStage=null;
    revisionUploads.clear();
    if(pendingRevisionJobs.length){pendingRevisionJobs.splice(0);refreshAttachmentList();}
    saveDraft.textContent="入力を保存";
  }
  function draftNotice(text){
    draftList.replaceChildren();
    const item=document.createElement("p");
    item.textContent=text;
    draftList.appendChild(item);
  }
  function draftRequest(path,method,payload){
    const options={method:method,credentials:"same-origin",headers:{"Content-Type":"application/json"}};
    if(payload) options.body=JSON.stringify(payload);
    return fetch(path,options).then(function(res){
      if(!res.ok) throw new Error("draft_http_"+res.status);
      return res.json();
    });
  }
  async function showScheduleList(){
    try{
      const data=await draftRequest("/schedules","GET");
      if(!data||!Array.isArray(data.schedules))throw new Error("schedule_list_invalid");
      const section=document.createElement("section");
      section.className="result-view";
      const heading=document.createElement("h3");
      heading.textContent="予約投稿一覧";
      section.appendChild(heading);
      if(!data.schedules.length){
        const empty=document.createElement("p");
        empty.textContent="予約済みの投稿はありません。";
        section.appendChild(empty);
      }
      data.schedules.forEach(function(entry){
        const wrapper=document.createElement("div");
        wrapper.className="draft-actions";
        const date=new Date(entry.publish_at*1000);
        const label=document.createElement("span");
        label.textContent=(Number.isFinite(date.getTime())?date.toLocaleString("ja-JP"):"日時不明")+
          " / "+({pending:"予約中",sending:"送信結果確認中",
                   needs_reconcile:"結果不明・再送禁止",
                   verified:"投稿確認済み",cancelled:"取消済み"})[entry.state];
        wrapper.appendChild(label);
        if(entry.state==="pending"){
          const input=document.createElement("input");
          input.type="datetime-local";
          input.setAttribute("aria-label","予約日時の変更");
          const change=document.createElement("button");
          change.type="button";change.textContent="日時を変更";
          change.addEventListener("click",async function(){
            const at=Math.floor(new Date(input.value).getTime()/1000);
            if(!Number.isSafeInteger(at)||at<=Math.floor(Date.now()/1000)){
              display("変更先には未来の日時を指定してください。","system");
              return;
            }
            change.disabled=true;
            try{
              if(!/^[0-9a-f]{64}$/.test(entry.expected_digest||""))
                throw new Error("schedule_digest_missing");
              await draftRequest("/schedules","POST",{
                action:"reschedule",schedule_id:entry.schedule_id,
                publish_at:at,expected_digest:entry.expected_digest,expected_at:entry.publish_at});
              refreshDrafts();
            }catch(error){
              display("予約日時を変更できませんでした。下書きと予約状態を確認してください。","system");
            }finally{change.disabled=false;}
          });
          const cancel=document.createElement("button");
          cancel.type="button";cancel.textContent="予約を取消";
          cancel.addEventListener("click",async function(){
            if(!window.confirm("この予約投稿を取り消しますか？"))return;
            cancel.disabled=true;
            try{
              const result=await draftRequest("/schedules","POST",{
                action:"cancel",schedule_id:entry.schedule_id});
              if(result.cancelled!==true)throw new Error("already_started");
              refreshDrafts();
            }catch(error){
              display("予約は送信処理開始済みか、取消できない状態です。","system");
            }finally{cancel.disabled=false;}
          });
          wrapper.append(input,change,cancel);
        }
        if(entry.state==="needs_reconcile"||entry.state==="sending"){
          const reconcile=document.createElement("button");
          reconcile.type="button";
          reconcile.textContent="投稿結果を確認（再投稿しない）";
          reconcile.addEventListener("click",async function(){
            reconcile.disabled=true;
            try{
              const result=await draftRequest("/schedules","POST",{
                action:"reconcile",schedule_id:entry.schedule_id});
              if(result.state==="verified"){
                display("既存の投稿IDとの読戻しを確認しました。再投稿はしていません。","system");
                refreshDrafts();
              }else{
                display("投稿結果を確定できません。重複投稿防止のため再送しません。","system");
              }
            }catch(error){
              display("照合できませんでした。元の予約と投稿台帳は保持しています。","system");
            }finally{reconcile.disabled=false;}
          });
          wrapper.appendChild(reconcile);
        }
        section.appendChild(wrapper);
      });
      draftList.appendChild(section);
    }catch(error){
      const notice=document.createElement("p");
      notice.textContent="予約一覧を読み取れませんでした。";
      draftList.appendChild(notice);
    }
  }
  function refreshDrafts(){
    if(draftBusy) return Promise.resolve();
    draftBusy=true;
    showDrafts.disabled=true;
    return draftRequest("/drafts?offset="+draftOffset+"&limit=100","GET").then(function(data){
      draftList.replaceChildren();
      const drafts=Array.isArray(data.drafts)?data.drafts:[];
      if(!Number.isInteger(data.total)||data.offset!==draftOffset||
         typeof data.has_next!=="boolean")throw new Error("draft_page_unverified");
      if(!drafts.length&&draftOffset===0){draftNotice("保存した下書きはありません。");return;}
      drafts.forEach(function(draft){
        const item=document.createElement("div");
        item.className="draft-item";
        const text=document.createElement("p");
        text.textContent=draft.publish_state==="published"||draft.publish_state==="deleted"
          ?(draft.current_text||draft.text):draft.text;
        const controls=document.createElement("div");
        controls.className="draft-actions";
        const load=document.createElement("button");
        load.type="button";
        load.textContent=draft.publish_state==="published"?"投稿後編集":"編集する";
        load.disabled=draft.publish_state==="deleted"||draft.publish_state==="changing";
        load.addEventListener("click",function(){
          if(!aiOpen&&draft.publish_state!=="published"){
            setTools(false);
            if(draft.locked===true){feedback.textContent="投稿処理の履歴がある下書きは変更できません。";return;}
            openDashboardAction("publisher.02",{draft_id:draft.id,text:draft.text,expected_text:draft.text});return;
          }
          if(!aiOpen&&draft.publish_state==="published"){setTools(false);dashboardPublishedEdit(draft);return;}
          if(sending||assistantBusy||saveDraft.disabled||pendingState){display("先の操作を完了または中断してから編集してください。入力は変更していません。","system");return;}
          if(draft.publish_state==="published"){
            resetDraftEdit();
            editingPublishedSourceId=draft.id;
            instruction.value=draft.current_text||draft.text;
            saveDraft.textContent="修正案を保存して確認";
            display("公開済み投稿の修正案を入力してください。"
              +"画像は添付欄から、保存済みメディアは保存履歴から選択できます。"
              +"添付を選ばなければ既存添付は保持します。保存後に変更内容を確認します。","system");
          }else{
            instruction.value=draft.text;
            if(draft.locked===true){
              resetDraftEdit();
              display("投稿処理の履歴があるため、この本文は変更できません。","system");
            }else{
              resetDraftEdit();
              editingDraftId=draft.id;
              editingOriginalText=draft.text;
              saveDraft.textContent="変更を保存";
              display("元の下書きIDを保持して編集します。まだTumblrへ送信していません。","system");
            }
          }
          instruction.focus();
        });
        const remove=document.createElement("button");
        remove.type="button";
        remove.textContent="削除";
        remove.disabled=draft.locked===true;
        remove.title=draft.locked===true?"投稿処理の履歴があるため削除できません":"保存した下書きだけを削除";
        remove.addEventListener("click",function(){
          if(!window.confirm("この下書きを削除しますか？")) return;
          draftRequest("/drafts/"+encodeURIComponent(draft.id),"DELETE").then(function(){
            if(editingDraftId===draft.id)resetDraftEdit();
            return refreshDrafts();
          },function(){
            display("下書きを削除できませんでした。投稿履歴のある下書きは保護されます。","system");
          });
        });
        const reuse=document.createElement("button");
        reuse.type="button";reuse.textContent="過去文から作り直す";
        reuse.addEventListener("click",async function(){
          reuse.disabled=true;
          try{
            const response=await fetch("/catalog-operations",{
              method:"POST",credentials:"same-origin",
              headers:{"Content-Type":"application/json"},
              body:JSON.stringify({action:"publisher.03",draft_id:draft.id})});
            if(!response.ok)throw new Error("reuse_failed");
            const created=await response.json();
            if(created.published!==false||created.source_draft_id!==draft.id)
              throw new Error("reuse_unverified");
            display("過去文を新しい下書きとして保存しました。公開はしていません。","system");
            refreshDrafts();
          }catch(error){
            display("過去文の作り直しに失敗しました。公開はしていません。","system");
            reuse.disabled=false;
          }
        });
        const suggest=document.createElement("button");
        suggest.type="button";suggest.textContent="タグを提案";
        suggest.addEventListener("click",async function(){
          suggest.disabled=true;
          try{
            const response=await fetch("/catalog-operations",{
              method:"POST",credentials:"same-origin",
              headers:{"Content-Type":"application/json"},
              body:JSON.stringify({action:"publisher.05",draft_id:draft.id})});
            if(!response.ok)throw new Error("tags_failed");
            const suggested=await response.json();
            if(!Array.isArray(suggested.suggestions))throw new Error("tags_unverified");
            display("観測済みタグの提案です。Tumblrへは付けていません。\n"+
                    (suggested.suggestions.join(" ")||"（観測済みタグはありません）"),"system");
          }catch(error){
            display("タグ提案を確認できませんでした。","system");
          }finally{suggest.disabled=false;}
        });
        const attach=document.createElement("button");
        attach.type="button";attach.textContent="画像・動画を添付";
        attach.disabled=draft.locked===true;
        attach.addEventListener("click",async function(){
          const raw=window.prompt("画像は a:添付ID、保存済み動画は m:job id。カンマ区切り。現在の添付一覧を置き換えます。Tumblrへは送りません。");
          if(!raw||!raw.trim())return;
          const attachmentIds=[];
          const mediaJobIds=[];
          const parts=raw.split(",").map(value=>value.trim());
          if(parts.some(value=>!/^[am]:[0-9a-f]{32}$/.test(value))||parts.length>5){display("添付IDの形式または件数が不正です。既存の添付は変更していません。","system");return;}
          for(const value of parts){(value.startsWith("a:")?attachmentIds:mediaJobIds).push(value.slice(2));}
          attach.disabled=true;
          try{
            const response=await fetch("/catalog-operations",{
              method:"POST",credentials:"same-origin",
              headers:{"Content-Type":"application/json"},
              body:JSON.stringify({action:"publisher.04",draft_id:draft.id,
                attachment_ids:attachmentIds,media_job_ids:mediaJobIds})});
            if(!response.ok)throw new Error("attach_failed");
            const bound=await response.json();
            if(bound.tumblr_upload!==false||bound.published!==false)throw new Error("attach_unverified");
            display("下書きへ添付しました。Tumblrへのアップロードはしていません。","system");
          }catch(error){
            display("添付できませんでした。Tumblrへは送っていません。","system");
          }finally{attach.disabled=false;}
        });
        const publish=document.createElement("button");
        publish.type="button";
        publish.textContent="Tumblrへ投稿";
        publish.setAttribute("aria-label","この下書きの投稿内容を確認");
        publish.disabled=draft.locked===true;
        publish.title=draft.locked===true?"この下書きには投稿処理履歴があります":"投稿本文の確認へ";
        publish.addEventListener("click",function(){
          publish.disabled=true;
          post({selected_action:"tumblr.publish_draft",
                selected_target:draft.id}).finally(function(){publish.disabled=false;});
        });
        const preview=document.createElement("button");
        preview.type="button";preview.textContent="プレビュー";
        preview.addEventListener("click",async function(){
          preview.disabled=true;
          try{
            const data=await draftRequest("/drafts/"+encodeURIComponent(draft.id)+
              "/preview","GET");
            if(data.verified!==true||data.draft_id!==draft.id||
               typeof data.text!=="string"||data.tumblr_upload!==false||
               data.external_publication!==false)throw new Error("draft_preview_unverified");
            const savedIds=function(value){
              return Array.isArray(value)&&value.every(function(item){
                return typeof item==="string"&&item.length>0&&item.length<=128;
              })?value:[];
            };
            const attachmentIds=savedIds(data.attachment_ids);
            const mediaJobIds=savedIds(data.media_job_ids);
            const tags=savedIds(data.tags);
            let authoring="";
            if(attachmentIds.length)authoring+="\\n画像添付ID："+attachmentIds.join("、");
            if(mediaJobIds.length)authoring+="\\n動画ジョブID："+mediaJobIds.join("、");
            if(tags.length)authoring+="\\n適用タグ："+tags.join("、");
            if(authoring)authoring+="\\nこれらは保存済みの参照です。Tumblrへはアップロードしていません。";
            display("保存済み下書きのプレビュー（Tumblr未送信）\\n"+
              data.text+authoring+"\\n公開処理状態："+data.publish_state+
              "。公開する場合は別途「Tumblrへ投稿」で確認してください。","system");
            renderDraftMedia(data);
          }catch(error){
            display("下書きプレビューを取得できませんでした。投稿はしていません。","system");
          }finally{preview.disabled=false;}
        });
        controls.append(load,reuse,suggest,attach,preview,publish,remove);
        if(draft.publish_state==="local" && draft.locked!==true &&
           /^[0-9a-f]{64}$/.test((draft.publish_digest||draft.text_digest)||"")){
          const schedule=document.createElement("button");
          schedule.type="button";
          schedule.textContent="予約投稿";
          schedule.setAttribute("aria-label","この下書きの予約日時を指定");
          schedule.addEventListener("click",function(){
            const wrapper=document.createElement("div");
            wrapper.className="draft-actions";
            const when=document.createElement("input");
            when.type="datetime-local";
            when.setAttribute("aria-label","予約日時");
            when.required=true;
            const set=document.createElement("button");
            set.type="button";
            set.textContent="この日時で予約";
            const cancel=document.createElement("button");
            cancel.type="button";
            cancel.textContent="閉じる";
            cancel.addEventListener("click",function(){wrapper.remove();});
            set.addEventListener("click",async function(){
              const timestamp=Math.floor(new Date(when.value).getTime()/1000);
              if(!Number.isSafeInteger(timestamp)||timestamp<=Math.floor(Date.now()/1000)){
                display("未来の予約日時を指定してください。まだ予約していません。","system");
                return;
              }
              if(!window.confirm("この本文を指定日時にTumblrへ予約投稿します。日時："+new Date(timestamp*1000).toLocaleString("ja-JP")+"。続行しますか？"))
                return;
              set.disabled=true;
              try{
                const saved=await draftRequest("/schedules","POST",{
                  action:"queue",draft_id:draft.id,publish_at:timestamp,
                  expected_digest:(draft.publish_digest||draft.text_digest)});
                display("予約を保存しました。ID："+saved.schedule_id+
                        "。送信結果は予約一覧で確認できます。","system");
                wrapper.remove();
                refreshDrafts();
              }catch(error){
                display("予約を保存できませんでした。本文の変更や既存予約を確認してください。","system");
              }finally{set.disabled=false;}
            });
            wrapper.append(when,set,cancel);
            item.appendChild(wrapper);
          });
          controls.appendChild(schedule);
        }
        if(draft.publish_state==="published"&&draft.provider_post_id){
          const deletePost=document.createElement("button");
          deletePost.type="button";
          deletePost.textContent="Tumblr投稿を削除";
          deletePost.setAttribute("aria-label","公開済みTumblr投稿の削除内容を確認");
          deletePost.addEventListener("click",function(){
            deletePost.disabled=true;
            post({selected_action:"tumblr.delete_post",selected_target:draft.id})
              .finally(function(){deletePost.disabled=false;});
          });
          controls.appendChild(deletePost);
        }
        if(draft.publish_state==="deleted"){
          const state=document.createElement("span");
          state.textContent="Tumblr側で削除確認済み";
          controls.appendChild(state);
        }
        if(draft.publish_state==="changing"){
          const state=document.createElement("span");
          state.textContent="前回の変更結果を照合するまで再送しません";
          const reconcile=document.createElement("button");
          reconcile.type="button";
          reconcile.textContent="投稿結果を再照合";
          reconcile.addEventListener("click",function(){
            reconcile.disabled=true;
            post({selected_action:"tumblr.reconcile_post",
                  selected_target:draft.id}).then(refreshDrafts)
              .finally(function(){reconcile.disabled=false;});
          });
          controls.append(state,reconcile);
        }
        item.append(text,controls);
        draftList.appendChild(item);
      });
      const pagination=document.createElement("div");
      pagination.className="draft-actions";
      const previous=document.createElement("button");
      previous.type="button";previous.textContent="前の100件";
      previous.disabled=draftOffset===0;
      previous.addEventListener("click",function(){
        draftOffset=Math.max(0,draftOffset-100);refreshDrafts();
      });
      const count=document.createElement("span");
      count.textContent=(drafts.length?draftOffset+1:0)+"～"+
        (draftOffset+drafts.length)+" / "+data.total+"件";
      const next=document.createElement("button");
      next.type="button";next.textContent="次の100件";
      next.disabled=!data.has_next;
      next.addEventListener("click",function(){draftOffset+=100;refreshDrafts();});
      pagination.append(previous,count,next);
      draftList.appendChild(pagination);
      showScheduleList();
    },function(){
      draftNotice("下書き一覧を取得できません。未認証、または保存先に接続できません。");
    }).finally(function(){draftBusy=false;showDrafts.disabled=false;});
  }
  async function savePublishedRevision(source,value){
    const files=pendingFiles.slice();
    const jobs=pendingRevisionJobs.map(job=>job.id);
    if(files.length+jobs.length>5||files.some(file=>!file.type.startsWith("image/")))
      throw new Error("revision_media_invalid");
    // Reuse the same local revision after an attachment failure. If the
    // owner removed all files after an uncertain bind, start an empty revision
    // rather than accidentally retaining the old selection.
    const refs=files.length+jobs.length;
    if(!revisionStage||revisionStage.source!==source||(!refs&&revisionStage.bindAttempt)){
      const saved=await draftRequest("/drafts","POST",{text:value});
      if(!saved||!(/^[0-9a-f]{32}$/).test(saved.id))throw new Error("revision_save_unverified");
      revisionStage={source:source,id:saved.id,text:saved.text,bindAttempt:false};
    }else if(revisionStage.text!==value){
      const saved=await draftRequest("/drafts/"+revisionStage.id,"PUT",
        {text:value,expected_text:revisionStage.text});
      if(!saved||saved.id!==revisionStage.id)throw new Error("revision_save_unverified");
      revisionStage.text=saved.text;
    }
    const imageIds=[];
    for(const file of files){
      let record=revisionUploads.get(file);
      if(!record){record=await uploadAttachment(file);revisionUploads.set(file,record);}
      if(!record||!(/^[0-9a-f]{32}$/).test(record.id)||!String(record.media_type).startsWith("image/"))
        throw new Error("revision_media_invalid");
      imageIds.push(record.id);
    }
    if(refs){
      revisionStage.bindAttempt=true;
      const result=await draftRequest("/catalog-operations","POST",{action:"publisher.04",
        draft_id:revisionStage.id,attachment_ids:imageIds,media_job_ids:jobs});
      if(result.verified!==true||result.draft_id!==revisionStage.id||result.published!==false||
         result.tumblr_upload!==false)throw new Error("revision_bind_unverified");
    }
    return revisionStage.id;
  }
  saveDraft.addEventListener("click",function(){
    const value=instruction.value.trim();
    if(!value){draftNotice("保存する文章を入力してください。");return;}
    if(draftBusy||assistantBusy||sending||saveDraft.disabled){draftNotice("処理中です。入力は保持しています。");return;}
    saveDraft.disabled=true;
    const sourcePost=editingPublishedSourceId;
    if(sourcePost){
      sending=true;sendButton.disabled=true;
      savePublishedRevision(sourcePost,value).then(async function(revision){
        if(editingPublishedSourceId!==sourcePost){
          display("修正案を保存しました。編集対象が変わったためTumblrへは送信していません。","system");
          return;
        }
        pendingFiles.splice(0);resetDraftEdit();refreshAttachmentList();draftOffset=0;
        display("修正案を保存しました。変更内容を確認してください。","system");
        await post({selected_action:"tumblr.edit_post",selected_target:sourcePost+":"+revision},true);
        await refreshDrafts();
      }).catch(function(){
        display("修正案または添付の保存を確認できませんでした。入力と選択を保持しています。Tumblrへは送信していません。","system");
      }).finally(function(){sending=false;sendButton.disabled=false;saveDraft.disabled=false;});
      return;
    }
    const wasEditing=Boolean(editingDraftId);
    const path=wasEditing?"/drafts/"+encodeURIComponent(editingDraftId):"/drafts";
    const method=wasEditing?"PUT":"POST";
    const payload=wasEditing?{text:value,expected_text:editingOriginalText}:{text:value};
    draftRequest(path,method,payload).then(function(saved){
      if(!wasEditing)draftOffset=0;
      resetDraftEdit();
      display(wasEditing
        ?"元の下書きを更新しました。Tumblrへは送信していません。"
        :"新しい下書きを保存しました。Tumblrへは送信していません。","system");
      return refreshDrafts();
    },function(){
      display("保存できませんでした。競合または投稿処理中の可能性があります。"
        +"元の本文・入力は変更していません。","system");
    }).finally(function(){saveDraft.disabled=false;});
  });
  showDrafts.addEventListener("click",function(){refreshDrafts();});
  instruction.addEventListener("focus",closeMobileTools);
  instruction.addEventListener("keydown",function(event){
    if(event.key==="Enter"&&(event.ctrlKey||event.metaKey)){
      event.preventDefault();
      form.requestSubmit();
    }
  });

  // The dashboard is only another presentation of the existing owner app.
  // Do not recreate the assistant, its input, pending confirmation or timers.
  const adminNav=document.getElementById("admin-nav");
  const adminDashboard=document.getElementById("admin-dashboard");
  const adminContent=document.getElementById("admin-content");
  const adminSelect=document.getElementById("admin-campaign");
  const adminRefresh=document.getElementById("admin-refresh");
  const adminUpdated=document.getElementById("admin-updated");
  const adminTitles={home:"ダッシュボード",operations:"Tumblr操作",campaign:"キャンペーン",entries:"応募管理",
    shipping:"当選・発送管理",mail:"メール送信",privacy:"個人情報の請求対応",settings:"運営設定",logs:"ログ・履歴"};
  const adminStates={open:"受付中",drawn:"抽選済み",closed:"終了",entered:"応募受付",
    winner:"当選",claimed:"受取手続済み",waitlisted:"補欠",expired:"失効",not_selected:"落選",
    pending:"未処理",sending:"送信中",verified:"送信記録確認済み",needs_reconcile:"結果未確認"};
  let adminPage="home",adminData=null,adminLoad=0,adminRender=0,entrySearch="";
  document.documentElement.dataset.adminPage="home";
  function adminElement(tag,value,cls){
    const el=document.createElement(tag);
    if(value!==undefined)el.textContent=String(value);
    if(cls)el.className=cls;
    return el;
  }
  function adminCard(title,parent){
    const el=adminElement("section",undefined,"admin-card");
    el.append(adminElement("h3",title));parent.append(el);return el;
  }
  function adminButton(parent,label,handler){
    const b=adminElement("button",label,"admin-action");b.type="button";
    b.addEventListener("click",handler);parent.append(b);return b;
  }
  function adminLink(parent,label,path){
    const a=adminElement("a",label,"admin-action");a.href=path;
    a.target="_blank";a.rel="noopener noreferrer";parent.append(a);return a;
  }
  function adminDate(value){return Number.isFinite(value)?new Date(value*1000).toLocaleString("ja-JP",{timeZone:"Asia/Tokyo"}):"未確認";}
  function adminCount(value){return Number.isSafeInteger(value)&&value>=0?value.toLocaleString("ja-JP"):"未確認";}
  function adminCampaign(){return adminData?.campaigns.find(row=>row.campaign_id===adminSelect.value);}
  function scrollWorkspaceTo(element){
    if(!window.matchMedia("(max-width:1099px)").matches)return;
    const workspace=document.querySelector(".workspace");
    const top=document.querySelector(".workspace-top");
    const sticky=window.getComputedStyle(top).position==="sticky"?top.getBoundingClientRect().height:0;
    workspace.scrollTop+=element.getBoundingClientRect().top-workspace.getBoundingClientRect().top-sticky;
  }
  function adminAsk(command,withCampaign=false){
    const row=adminCampaign();
    if(withCampaign&&!row){feedback.textContent="対象キャンペーンを選択してください。";return;}
    if(aiOpen)setAiOpen(false);
    if(command==="登録タグ一覧"||command==="登録タグを追加"){adminNavigate("operations");dashboardTagRequest();return;}
    if(command==="結果確認の案内を送る")command="campaign.08";
    if(command==="招待コードでコミュニティに参加したい"){adminNavigate("operations");secureInviteInput(true);return;}
    openDashboardAction(command,withCampaign?{campaign_id:row.campaign_id}:{});
  }
  function adminActions(parent,items){
    const grid=adminElement("div",undefined,"admin-actions");parent.append(grid);
    for(const [label,fn] of items)adminButton(grid,label,fn);
    return grid;
  }
  function adminNavigate(page){
    if(!Object.prototype.hasOwnProperty.call(adminTitles,page))return;
    adminPage=page;
    document.documentElement.dataset.adminPage=page;
    document.getElementById("dashboard-tools").hidden=aiOpen||page!=="operations";
    document.documentElement.classList.remove("nav-open");
    document.getElementById("nav-toggle").setAttribute("aria-expanded","false");
    for(const b of document.querySelectorAll("#admin-nav [data-admin],#mobile-nav [data-admin]")){
      if(b.dataset.admin===page)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
    }
    document.getElementById("admin-title").textContent=adminTitles[page];
    renderAdmin();adminDashboard.scrollTop=0;
    if(page!=="home")scrollWorkspaceTo(adminDashboard);
    else if(window.matchMedia("(max-width:1099px)").matches&&page==="home")document.querySelector(".workspace").scrollTop=0;
  }
  function adminTable(parent,columns,rows,emptyText){
    if(!rows.length){parent.append(adminElement("p",emptyText||"記録はありません。"));return;}
    const wrap=adminElement("div",undefined,"admin-table-wrap");
    const table=adminElement("table",undefined,"admin-table");
    const head=table.createTHead().insertRow();
    for(const col of columns){const th=adminElement("th",col[0]);th.scope="col";head.append(th);}
    const body=table.createTBody(),pager=adminElement("div",undefined,"admin-pager");
    let page=0;
    function draw(){
      body.replaceChildren();pager.replaceChildren();
      for(const row of rows.slice(page*25,(page+1)*25)){
        const tr=body.insertRow();
        for(const [label,read] of columns){const td=tr.insertCell();td.dataset.label=label;td.textContent=String(read(row)??"未確認");}
      }
      if(rows.length>25){
        const prev=adminButton(pager,"前へ",()=>{page--;draw();});prev.disabled=page===0;
        pager.append(adminElement("small",(page*25+1)+"〜"+Math.min((page+1)*25,rows.length)+" / "+rows.length+"件"));
        const next=adminButton(pager,"次へ",()=>{page++;draw();});next.disabled=(page+1)*25>=rows.length;
      }
    }
    wrap.append(table);parent.append(wrap,pager);draw();
  }
  const entryCols=[["応募日時",r=>adminDate(r.entered_at)],["応募者ID",r=>r.applicant_id],
    ["状態",r=>adminStates[r.status]||r.status]];
  const ADMIN_ICONS={home:"M3 10 12 3l9 7v11h-6v-7H9v7H3z",file:"M6 3h9l4 4v14H6zM9 10h7m-7 4h7m-7 4h5",bell:"M18 8a6 6 0 0 0-12 0c0 7-3 8-3 9h18c0-1-3-2-3-9m-9 12a3 3 0 0 0 6 0",box:"M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5m-9 5v10",scale:"M12 3v18m-6 0h12M3 7h18M5 7l-3 7h6zm14 0-3 7h6z",shield:"M12 3l8 3v7c0 4-4 7-8 9-4-2-8-5-8-9V6z",settings:"M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8m0-6v4m0 12v4M2 12h4m12 0h4M5 5l3 3m8 8 3 3M5 19l3-3m8-8 3-3",search:"M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14m5 12 6 6",target:"M12 3a9 9 0 1 0 9 9m-9-5a5 5 0 1 0 5 5m-5 0 9-9m-4 0h4v4",send:"M2 10 22 2l-8 20-4-8zm8 4L22 2",trash:"M4 7h16m-10 0V3h4v4M6 7l1 14h10l1-14m-8 4v6m4-6v6",truck:"M2 5h13v12H2zM15 9h4l3 4v4h-7m-9 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4m12 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4",megaphone:"M3 9h5l12-5v16L8 15H3zm5 6 2 6h4l-2-4",clock:"M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18m0 4v5l4 2",mail:"M3 5h18v14H3zm0 0 9 8 9-8",link:"M10 7l3-3a5 5 0 0 1 7 7l-3 3m-3 3-3 3a5 5 0 0 1-7-7l3-3m1 6 8-8",edit:"M4 20h5L21 8l-5-5L4 15zM13 6l5 5",gift:"M3 9h18v12H3zM2 6h20v3H2zm10 0v15M12 6c-9 0-6-8 0 0 6-8 9 0 0 0",image:"M3 3h18v18H3zm0 15 6-6 4 4 3-3 5 5M8 7h1",users:"M8 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8m-6 18v-3a6 6 0 0 1 12 0v3m3-17a4 4 0 0 1 0 8m2 2a5 5 0 0 1 3 4v3",chart:"M3 21V3m0 18h18M8 17v-6m5 6V6m5 11V9"};
  function adminIcon(name){
    const ns=document.querySelector("#goal-grid svg").namespaceURI,svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 24 24");svg.setAttribute("aria-hidden","true");svg.setAttribute("class","admin-icon");
    const p=document.createElementNS(ns,"path");p.setAttribute("d",ADMIN_ICONS[name]||ADMIN_ICONS.file);svg.appendChild(p);return svg;
  }
  function homeCard(parent,cls,title,icon){
    const section=adminElement("section",undefined,"admin-card home-card "+cls);
    const head=adminElement("h3",undefined,"home-card-heading");head.append(adminIcon(icon),document.createTextNode(title));section.append(head);parent.append(section);return section;
  }
  function adminOverview(parent,row){
    const card=homeCard(parent,"home-overview","キャンペーン状況","megaphone");
    const head=card.querySelector("h3");
    if(row){head.append(adminElement("span",row.accepting?"実施中":adminStates[row.state]||row.state,"admin-status"));card.append(adminElement("p",row.title,"campaign-current-title"));}
    const stats=adminElement("div",undefined,"admin-stats");
    const waiting=row&&Number.isInteger(row.notices)&&Number.isInteger(row.notices_verified)?row.notices-row.notices_verified:null;
    for(const [label,value] of [["応募",row?.entries],["通知待ち",waiting],["発送待ち",row?.shipping_pending],["削除期限",row?.retention_due]]){
      const stat=adminElement("div",undefined,"admin-stat");
      stat.append(adminElement("span",label),adminElement("strong",adminCount(value)));stats.append(stat);
    }
    card.append(stats);
  }
  function dashboardHome(parent,row,generation){
    const grid=adminElement("div",undefined,"home-grid");parent.append(grid);
    adminOverview(grid,row);
    const quick=adminElement("section",undefined,"home-quick");grid.append(quick);
    for(const [label,icon,handler] of [
      ["抽選実行","target",()=>adminAsk("抽選を実行",true)],["結果通知","send",()=>adminNavigate("mail")],
      ["発送管理","box",()=>adminNavigate("shipping")],["法定請求","scale",()=>adminNavigate("privacy")],
      ["削除期限","trash",()=>adminNavigate("shipping")]]){
      const b=adminButton(quick,label,handler);b.prepend(adminIcon(icon));
    }
    const shipping=homeCard(grid,"home-shipping","当選者・発送管理","truck");
    adminButton(shipping.querySelector("h3"),"一覧を見る",()=>adminNavigate("shipping"));
    if(row){
      const area=adminElement("div",undefined,"shipping-controls");shipping.append(area);
      renderShippingControls(area,row.campaign_id,()=>refreshAdmin(),()=>generation===adminRender);
    }else shipping.append(adminElement("p","対象キャンペーンがありません。"));
    const privacy=homeCard(grid,"home-privacy","個人情報請求","scale");
    privacy.querySelector("h3").append(adminElement("span",adminCount(adminData.privacy_pending)+"件","home-count"));
    privacy.append(adminElement("p","本人からの個人情報に関する請求（開示・削除等）に対応します。"));
    const privacyActions=adminElement("div",undefined,"admin-actions");privacy.append(privacyActions);
    adminLink(privacyActions,"回答する","/privacy/requests");adminLink(privacyActions,"受付一覧","/privacy/requests");
    const notice=homeCard(grid,"home-notices","通知キュー","bell");
    adminButton(notice,"メール送信："+(adminData.mail_configured?"送信設定あり":"未確認"),()=>adminNavigate("mail")).prepend(adminIcon("mail"));
    const noticeWaiting=row&&Number.isInteger(row.notices)&&Number.isInteger(row.notices_verified)?row.notices-row.notices_verified:null;
    adminButton(notice,"通知待ち："+adminCount(noticeWaiting)+"件（全経路）",()=>adminNavigate("mail")).prepend(adminIcon("send"));
    adminButton(notice,"Telegram通知："+adminCount(row?.telegram_notice_pending)+"件（確認できた通知先のみ）",()=>adminNavigate("mail")).prepend(adminIcon("send"));
    const policy=homeCard(grid,"home-policy","ポリシー","shield");
    if(adminData.privacy_published)adminLink(policy,"プライバシーポリシー","/privacy").prepend(adminIcon("file"));
    else policy.append(adminElement("p","プライバシーポリシー未公開"));
    adminButton(policy,"14日後削除",()=>adminNavigate("shipping")).prepend(adminIcon("clock"));
    if(row?.public_link&&/^[A-Za-z0-9_-]{24}$/.test(row.public_link))adminLink(policy,"公開URL確認","/participate?"+new URLSearchParams({link:row.public_link})).prepend(adminIcon("link"));
    else policy.append(adminElement("p","公開URL：未発行または未確認"));
    const recent=homeCard(grid,"home-recent","最近のアクティビティ","clock");
    for(const event of row?.activity||[]){const item=adminElement("div",undefined,"activity-row");item.append(adminIcon(event.kind==="notice"?"mail":event.kind==="shipping"?"box":"users"),adminElement("span",event.applicant_id+"："+event.label),adminElement("time",adminDate(event.at)));recent.append(item);}
    if(!row?.activity?.length)recent.append(adminElement("p",row?.purged?"個人情報削除済み":"記録はありません。"));
    adminButton(recent,"すべての履歴を見る",()=>adminNavigate("logs"));
    const operations=homeCard(grid,"home-operations","Tumblr操作","search");
    for(const [label,id,icon] of [["巡回","discovery","search"],["タグ管理","tags","file"],["フォロー","engagement","users"],["投稿","publisher","edit"],["メディア","media","image"],["集計","analytics","chart"],["紹介","referral","send"],["ライブラリ","library","file"]]){
      adminButton(operations,label,async()=>{adminNavigate("operations");if(id==="tags"){dashboardTagRequest();return;}try{await loadDashboardSchema();areaSelect.value=id;dashboardActions();if(id==="discovery")document.getElementById("direct-patrol").open=true;}catch(error){feedback.textContent="操作一覧を取得できません。";}}).prepend(adminIcon(icon));
    }
  }
  function adminCampaignCard(parent,row){
    const card=adminCard("現在のキャンペーン",parent);
    if(!row){card.append(adminElement("p","登録されたキャンペーンはありません。"));return card;}
    card.append(adminElement("span",row.accepting?"受付中":row.state==="open"?"締切済み":adminStates[row.state]||row.state,"admin-status"),
      adminElement("h2",row.title,"admin-campaign-title"),
      adminElement("p","景品："+row.prize),
      adminElement("p","応募期間："+adminDate(row.starts_at)+" 〜 "+adminDate(row.deadline)),
      adminElement("p","当選予定人数："+adminCount(row.planned_winners)+"名"));
    if(row.purged)card.append(adminElement("p","個人情報削除済み。保持された集計のみ表示しています。"));
    const grid=adminActions(card,[["キャンペーンを管理",()=>adminNavigate("campaign")]]);
    if(row.public_link&&/^[A-Za-z0-9_-]{24}$/.test(row.public_link))
      adminLink(grid,"応募ページを開く","/participate?"+new URLSearchParams({link:row.public_link}));
    return card;
  }
  function adminStatus(parent,row){
    const card=adminCard("運営情報・お知らせ",parent);
    card.append(adminElement("p","データ取得："+adminDate(adminData.as_of)),
      adminElement("p","メール設定："+(adminData.mail_configured?"構成確認済み（配信結果とは別）":"未設定または確認できません")),
      adminElement("p","プライバシーポリシー："+(adminData.privacy_published?"公開設定済み":"未公開")),
      adminElement("p","未対応の個人情報請求："+adminCount(adminData.privacy_pending)+"件"));
    if(row)card.append(adminElement("p","発送先登録済み・未発送処理："+adminCount(row.shipping_pending)+"件"));
    return card;
  }
  async function adminRows(parent,row,action,columns,key,generation){
    const status=adminElement("p","取得中…");parent.append(status);
    try{
      const data=await libraryRequest("/campaigns",{action,campaign_id:row.campaign_id});
      if(generation!==adminRender)return;
      if(!Array.isArray(data[key]))throw Error("invalid");
      status.textContent="全 "+data[key].length+" 件";
      if(key==="entries"){
        const controls=adminElement("div",undefined,"entry-list-controls");parent.append(controls);
        const search=document.createElement("input");search.type="search";search.placeholder="応募者ID・ブログ名・Telegram名";search.setAttribute("aria-label","応募者検索");search.value=entrySearch;controls.append(search);
        const tabs=adminElement("div",undefined,"entry-filter-tabs");controls.append(tabs);const list=adminElement("div",undefined,"entry-filter-list");parent.append(list);
        let selected="all";const draw=()=>{const term=search.value.trim().toLocaleLowerCase();const rows=data[key].filter(r=>(selected==="all"||selected==="winner"&&["winner","claimed","expired"].includes(r.status)||selected==="shipping"&&r.status==="claimed"&&Boolean(row.awaiting_shipping_ids?.includes(r.applicant_id)))&&(!term||[r.applicant_id,r.tumblr_blog,r.telegram_username].some(v=>typeof v==="string"&&v.toLocaleLowerCase().includes(term))));list.replaceChildren();status.textContent=rows.length+" / "+data[key].length+" 件";adminTable(list,columns,rows,"条件に一致する応募者はいません。");};
        for(const [id,label] of [["all","すべて"],["winner","当選"],["shipping","発送待ち"]]){const button=adminButton(tabs,label,()=>{selected=id;for(const b of tabs.querySelectorAll("button"))b.setAttribute("aria-pressed",String(b===button));draw();});button.setAttribute("aria-pressed",String(id==="all"));}
        search.addEventListener("input",draw);entrySearch="";draw();
      }else adminTable(parent,columns,data[key]);
    }catch(error){if(generation===adminRender)status.textContent="取得できませんでした。更新してください。";}
  }
  async function renderShippingControls(area,campaign,onChanged=()=>{},isCurrent=()=>true){
    area.replaceChildren();
    const state=adminElement("p","取得中…");area.append(state);
    try{
      const data=await libraryRequest("/campaigns",{action:"shipping_status",campaign_id:campaign});
      if(!isCurrent())return;
      if(!Array.isArray(data.claims))throw Error("invalid");
      state.textContent=data.purged_at?"個人情報削除済み":data.expires_at?
        "受取期限・削除予定："+adminDate(data.expires_at):
        data.supported===true?"結果通知完了後、14日間で受付終了・個人情報削除":"発送先登録："+data.claims.length+"件（14日ルール対象外）";
      if(data.bridge_cleanup_pending>0)area.append(adminElement("p","Bot側の削除確認待ち："+data.bridge_cleanup_pending+"件（自動再試行）"));
      if(data.purged_at&&data.unshipped_count_at_purge>0)area.append(adminElement("p","削除時に発送済み登録のなかった受取申請："+data.unshipped_count_at_purge+"件"));
      if(data.claims.length)area.append(adminElement("p","未処理："+data.claims.length+"件／賞品合計："+data.pending_units+"個。受取期限までに発送処理を完了してください。"));
      for(const claim of data.claims){
        const line=adminElement("div",undefined,"admin-shipment");
        const label=adminElement("span",claim.applicant_id+"／賞品："+claim.quantity+"個／登録："+adminDate(claim.submitted_at));
        const person=adminElement("div",undefined,"shipment-person");person.append(adminIcon("users"),label,adminElement("span","受取手続き済み","shipment-badge"));line.append(person);
        const button=adminButton(line,"発送済み・削除",async()=>{
          if(!window.confirm("発送済みですか？この応募者の氏名・郵便番号・住所を削除します。元に戻せません。"))return;
          button.disabled=true;
          try{
            const result=await libraryRequest("/campaigns",{action:"shipping_delete",campaign_id:campaign,applicant_id:claim.applicant_id,submitted_at:claim.submitted_at});
            if(result.deleted!==true)throw Error("unverified");
            label.textContent="発送済み・発送先削除済み";button.remove();
            onChanged();
          }catch(error){button.disabled=false;state.textContent="削除結果を確認できません。更新して状態を確認してください。";}
        });
        area.append(line);
      }
      const row=adminData?.campaigns.find(x=>x.campaign_id===campaign);
      for(const candidate of row?.awaiting_claim||[]){const line=adminElement("div",undefined,"admin-shipment");const person=adminElement("div",undefined,"shipment-person");person.append(adminIcon("users"),adminElement("span",candidate.applicant_id),adminElement("span",candidate.notice_verified?"通知記録確認済み":"通知未確認","shipment-badge notice-pending"));line.append(person);adminButton(line,"発送情報を確認",()=>{adminNavigate("shipping");});area.append(line);}
      if(data.public_result_required===true&&!data.purged_at){
        if(data.public_result_post_id)area.append(adminElement("p","Tumblr結果発表：公開確認済み"));
        else {
          const publish=adminButton(area,"Tumblr結果発表を投稿",async()=>{
            publish.disabled=true;
            try{
              const preview=await libraryRequest("/campaigns",{action:"result_announcement_preview",campaign_id:campaign});
              if(!preview.announcement){state.textContent="抽選確定後に結果発表できます。";publish.disabled=false;return;}
              if(!window.confirm(preview.announcement.text+"\n\nこの結果発表を公開しますか？")){publish.disabled=false;return;}
              const result=await libraryRequest("/campaigns",{action:"publish_result_announcement",campaign_id:campaign,expected_digest:preview.announcement.digest});
              if(result.verified!==true)throw Error("unverified");
              await renderShippingControls(area,campaign,onChanged,isCurrent);onChanged();
            }catch(error){publish.disabled=false;state.textContent="結果発表の公開を確認できません。再照合してください。";}
          });
        }
      }
      if(data.supported===true&&!data.completed_at&&!data.purged_at){
        const finish=adminButton(area,"結果通知完了（14日開始）",async()=>{
          if(!window.confirm("結果通知を終了しますか？通知完了が確認できる場合、14日後に個人情報を削除します。"))return;
          finish.disabled=true;
          try{
            await libraryRequest("/campaigns",{action:"notification_complete",campaign_id:campaign});
            await renderShippingControls(area,campaign,onChanged,isCurrent);onChanged();
          }catch(error){finish.disabled=false;state.textContent="結果通知が未完了、または対象外です。";}
        });
      }
    }catch(error){if(isCurrent())state.textContent="発送状況を取得できません。";}
  }
  function adminShipping(parent,row,generation){
    const card=adminCard("発送処理",parent),area=adminElement("div",undefined,"shipping-controls");
    card.append(area);
    renderShippingControls(area,row.campaign_id,()=>refreshAdmin(),()=>generation===adminRender);
  }
  function renderAdmin(){
    const generation=++adminRender;
    adminContent.replaceChildren();
    document.getElementById("mobile-draw").hidden=true;
    if(adminPage==="operations"){document.getElementById("dashboard-tools").scrollIntoView({block:"nearest"});return;}
    if(!adminData){adminContent.append(adminElement("p","管理データを取得中、または取得できません。更新してください。"));return;}
    const row=adminCampaign();
    document.getElementById("mobile-draw").hidden=aiOpen||adminPage!=="home"||!row||row.state!=="open"||row.accepting;
    if(adminPage==="home"){
      dashboardHome(adminContent,row,generation);
    }else if(adminPage==="campaign"){
      const layout=adminElement("div",undefined,"campaign-reference-grid");adminContent.append(layout);
      const stats=adminElement("section",undefined,"campaign-reference-stats");layout.append(stats);
      for(const [name,val,icon] of [["応募数",row?.entries,"users"],["当選者数",row?.winners,"gift"],["発送済み",row?.shipped,"truck"],["未対応の請求",adminData.privacy_pending,"mail"]]){
        const tile=adminElement("div",undefined,"admin-card campaign-reference-stat");
        tile.append(adminIcon(icon),adminElement("span",name),adminElement("strong",adminCount(val)+"件"));stats.append(tile);
      }
      const current=adminCampaignCard(layout,row);current.classList.add("campaign-reference-current");
      const shortcut=adminCard("クイック操作",layout);shortcut.classList.add("campaign-reference-quick");
      const shortcutGrid=adminElement("div",undefined,"campaign-shortcuts");shortcut.append(shortcutGrid);
      for(const [label,icon,page] of [["応募を確認","users","entries"],["発送を処理","truck","shipping"],["メールを送信","mail","mail"],["個人情報の請求対応","file","privacy"]]){
        adminButton(shortcutGrid,label,()=>adminNavigate(page)).prepend(adminIcon(icon));
      }
      const recent=adminCard("最近の応募",layout);recent.classList.add("campaign-reference-recent");
      adminTable(recent,entryCols,row?.recent||[],row?.purged?"個人情報削除済み":"応募はありません。");adminButton(recent,"すべての応募を見る",()=>adminNavigate("entries"));
      const memo=adminStatus(layout,row);memo.classList.add("campaign-reference-memo");
      const card=adminCard("キャンペーン操作",layout);card.classList.add("campaign-reference-actions");
      const actions=adminActions(card,[["新規企画を作る",()=>adminAsk("新規企画を作る")],
        ["企画文を作る",()=>adminAsk("企画文を作る",true)],
        ["応募条件を設定",()=>adminAsk("応募条件を設定",true)],
        ["応募締切を変更",()=>adminAsk("応募締切を変更",true)],
        ["抽選を実行",()=>adminAsk("抽選を実行",true)],
        ["企画結果を見る",()=>adminAsk("企画結果を見る",true)],
        ["企画を終了",()=>adminAsk("企画を終了",true)]]);
      const buttons=actions.querySelectorAll("button");
      for(let i=1;i<buttons.length;i++)buttons[i].disabled=!row||row.purged||(i===2||i===3||i===4?row.state!=="open":i===6?row.state==="closed":false);
    }else if(adminPage==="entries"){
      const card=adminCard("応募者一覧",adminContent);
      if(row)adminRows(card,row,"entries",entryCols.concat([["Tumblr",r=>r.tumblr_blog||"—"],["Telegram",r=>r.telegram_username||"—"]]),"entries",generation);
      else card.append(adminElement("p","対象キャンペーンがありません。"));
      adminButton(card,"重複・無効候補を見る",()=>adminAsk("重複・無効候補を見る",true)).disabled=!row||row.purged;
    }else if(adminPage==="shipping"){
      const card=adminCard("当選・発送状況",adminContent);
      if(row){
        card.append(adminElement("p","当選記録："+adminCount(row.winners)+"件"),
          adminElement("p","発送処理済み："+adminCount(row.shipped)+"件"),
          adminElement("p","発送先登録済み・未発送処理："+adminCount(row.shipping_pending)+"件"));
        adminLink(card,"発送先一覧（運営者専用）","/campaigns/shipping?"+new URLSearchParams({campaign:row.campaign_id}));
        adminShipping(adminContent,row,generation);
        adminActions(card,[["応募状況を見る",()=>adminAsk("応募状況を見る",true)],
          ["企画結果を見る",()=>adminAsk("企画結果を見る",true)],
          ["期限切れを確認",()=>adminAsk("期限切れを確認",true)]]);
      }else card.append(adminElement("p","対象キャンペーンがありません。"));
    }else if(adminPage==="mail"){
      const card=adminCard("結果通知・メール",adminContent);
      card.append(adminElement("p",adminData.mail_configured?"送信設定あり。実際の配信成功は通知記録で確認してください。":"送信設定を確認できません。"));
      const notice=adminButton(card,row?.result_mode==="self_check"?"結果確認の案内を送る":"当選者へ通知",()=>adminAsk(row?.result_mode==="self_check"?"結果確認の案内を送る":"当選者へ通知",true));
      notice.disabled=!row||row.state!=="drawn"||row.purged;
      if(row)adminRows(card,row,"notices",[["通知ID",r=>r.event_id],["通知状態",r=>adminStates[r.state]||r.state]],"notices",generation);
    }else if(adminPage==="privacy"){
      const card=adminCard("個人情報保護",adminContent);
      card.append(adminElement("p","未対応の請求："+adminCount(adminData.privacy_pending)+"件"),
        adminElement("p","請求内容・個人情報はAIへの入力に使用しません。"));
      adminLink(card,"請求の受付・回答管理","/privacy/requests");
      if(adminData.privacy_published){
        adminLink(card,"プライバシーポリシー","/privacy");
        adminLink(card,"個人情報の請求受付（公開）","/privacy/request");
      }
    }else if(adminPage==="settings"){
      adminStatus(adminContent,row);
      const card=adminCard("接続・運営設定",adminContent);
      adminActions(card,[["Tumblr設定を確認",()=>showOAuthSettings()],["Tumblr連携",()=>connect.click()],
        ["ライブラリ",()=>openDashboardAction("library.01")],["下書き一覧",()=>{adminNavigate("operations");setTools(true);refreshDrafts();}],
        ["登録タグ一覧",()=>adminAsk("登録タグ一覧")],["登録タグを追加",()=>adminAsk("登録タグを追加")],
        ["API利用上限",()=>adminAsk("TumblrのAPI利用上限を見る")],["Tumblrアカウント情報",()=>adminAsk("Tumblrのアカウント情報を見る")],
        ["Tumblr本体の下書き",()=>adminAsk("Tumblr本体の下書き一覧を見る")],["Tumblr予約一覧",()=>adminAsk("Tumblr本体の予約投稿一覧を見る")],
        ["ブロック一覧",()=>adminAsk("Tumblrのブロック一覧を見る")],["タグフィルター",()=>adminAsk("Tumblrのフィルター済みタグ一覧を見る")],
        ["内容フィルター",()=>adminAsk("Tumblrのフィルター済み内容一覧を見る")],["参加コミュニティ",()=>adminAsk("参加中のTumblrコミュニティ一覧を見る")]]);
      const filters=adminCard("Tumblr表示フィルター",adminContent);
      adminActions(filters,[["タグを隠す",()=>adminAsk("Tumblrのタグフィルターを追加する")],
        ["タグフィルター解除",()=>adminAsk("Tumblrのタグフィルターを解除する")],
        ["内容を隠す",()=>adminAsk("Tumblrの内容フィルターを追加する")],
        ["内容フィルター解除",()=>adminAsk("Tumblrの内容フィルターを解除する")]]);
      const management=adminCard("Tumblrブログ管理",adminContent);
      adminActions(management,[["ブログをブロック",()=>adminAsk("指定ブログをブロックする")],["匿名投稿者をブロック",()=>adminAsk("匿名投稿者をブロックする")],
        ["複数ブログをブロック",()=>adminAsk("指定ブログをまとめてブロックする")],["ブロック解除",()=>adminAsk("指定ブログのブロックを解除する")],
        ["匿名ブロック全解除",()=>adminAsk("匿名ブロックをすべて解除する")],["予約順変更",()=>adminAsk("Tumblr予約投稿の順番を変更する")],
        ["予約順シャッフル",()=>adminAsk("Tumblr予約投稿の順番をシャッフルする")],["投稿通知ミュート",()=>adminAsk("指定投稿の通知をミュートする")],
        ["投稿通知ミュート解除",()=>adminAsk("指定投稿の通知ミュートを解除する")],
        ["フォロー解除",()=>adminAsk("指定ブログのフォローを解除する")],["スキ解除",()=>adminAsk("指定投稿のスキを解除する")]]);
      const community=adminCard("Tumblrコミュニティ操作",adminContent);
      adminActions(community,[["リアクション追加",()=>adminAsk("コミュニティ投稿にリアクションする")],["リアクション解除",()=>adminAsk("コミュニティ投稿のリアクションを解除する")],
        ["ミュート",()=>adminAsk("コミュニティをミュートする")],["ミュート解除",()=>adminAsk("コミュニティのミュートを解除する")]]);
      const communityAdmin=adminCard("Tumblrコミュニティ管理",adminContent);
      adminActions(communityAdmin,[["設定変更",()=>adminAsk("コミュニティの設定を変更する")],["参加",()=>adminAsk("コミュニティに参加する")],["招待コードで参加",()=>adminAsk("招待コードでコミュニティに参加したい")],
        ["退出",()=>adminAsk("コミュニティから退出する")],["メンバー除外",()=>adminAsk("コミュニティのメンバーを除外する")],
        ["役割変更",()=>adminAsk("コミュニティのメンバー役割を変更する")],["招待",()=>adminAsk("コミュニティにメンバーを招待する")],
        ["招待取消",()=>adminAsk("コミュニティの招待を取り消す")],["自分への招待辞退",()=>adminAsk("コミュニティへの招待を辞退する")],
        ["招待リンク再発行",()=>adminAsk("コミュニティの招待リンクを再発行する")]]);
      const postApi=adminCard("Tumblr本体の投稿操作",adminContent);
      adminActions(postApi,[["NPF投稿作成",()=>adminAsk("NPF形式でTumblr投稿を作成する")],
        ["NPF投稿編集",()=>adminAsk("NPF形式で既存Tumblr投稿を編集する")],
        ["NPFリブログ",()=>adminAsk("NPF形式でTumblr投稿をリブログする")],
        ["旧形式投稿作成",()=>adminAsk("旧形式でTumblr投稿を作成する")],
        ["旧形式投稿編集",()=>adminAsk("旧形式で既存Tumblr投稿を編集する")],
        ["旧形式リブログ",()=>adminAsk("旧形式でTumblr投稿をリブログする")],
        ["投稿ID指定削除",()=>adminAsk("指定IDのTumblr投稿を削除する")]]);
      const official=adminCard("Tumblr公式情報",adminContent);
      adminActions(official,[["ブログ詳細",()=>adminAsk("ブログの詳細情報を見る")],["条件指定で投稿取得",()=>adminAsk("指定ブログの投稿を条件指定して取得する")],
        ["アバター",()=>adminAsk("ブログのアバターを見る")],
        ["指定ブログのスキ",()=>adminAsk("指定ブログのスキ投稿を見る")],
        ["指定ブログのフォロー先",()=>adminAsk("指定ブログのフォロー先を見る")],
        ["指定ブログのフォロワー",()=>adminAsk("指定ブログのフォロワーを条件指定して取得する")],
        ["自分のフォロー先",()=>adminAsk("自分のフォロー先を条件指定して取得する")],
        ["タグ投稿の条件取得",()=>adminAsk("タグ投稿を条件指定して取得する")],
        ["フォロー関係",()=>adminAsk("指定ブログからのフォロー状態を見る")],
        ["ダッシュボード投稿",()=>adminAsk("Tumblrダッシュボードの投稿を見る")],
        ["自分のスキ",()=>adminAsk("自分がスキを付けたTumblr投稿を見る")],
        ["通知履歴",()=>adminAsk("Tumblrの通知履歴を見る")],
        ["投稿のノート",()=>adminAsk("指定投稿のノートを見る")],
        ["投稿詳細",()=>adminAsk("指定投稿の詳細情報を見る")],
        ["投稿募集",()=>adminAsk("Tumblr本体の投稿募集一覧を見る")],
        ["コミュニティ詳細",()=>adminAsk("Tumblrコミュニティの詳細を見る")],
        ["コミュニティ投稿",()=>adminAsk("コミュニティの投稿一覧を見る")],
        ["コミュニティメンバー",()=>adminAsk("コミュニティのメンバー一覧を見る")],
        ["保留中の招待",()=>adminAsk("コミュニティの保留中の招待を見る")],
        ["自分への招待",()=>adminAsk("自分へのコミュニティ招待を確認する")]]);
      const status=adminElement("p","AI接続設定を取得中…");card.append(status);
      libraryRequest("/ai/status").then(data=>{if(generation===adminRender)status.textContent=
        "AI設定："+(data.configured?"設定あり":"未設定")+"／実接続："+(data.provider_verified?"確認済み":"未確認");}).catch(()=>{if(generation===adminRender)status.textContent="AI設定を取得できません。";});
    }else if(adminPage==="logs"){
      const card=adminCard("操作履歴",adminContent);
      adminActions(card,[["交流履歴を見る",()=>adminAsk("交流履歴を見る")],
        ["保存状況を見る",()=>adminAsk("保存状況を見る")],["今日の集計",()=>adminAsk("今日の集計")],
        ["企画結果を見る",()=>adminAsk("企画結果を見る",true)]]);
      if(row)adminRows(card,row,"notices",[["通知ID",r=>r.event_id],["通知状態",r=>adminStates[r.state]||r.state]],"notices",generation);
    }
  }
  async function refreshAdmin(){
    const seq=++adminLoad;adminRefresh.disabled=true;adminUpdated.textContent="取得中…";
    try{
      const data=await libraryRequest("/admin/summary");
      if(seq!==adminLoad)return;
      if(!Array.isArray(data.campaigns))throw Error("invalid_admin");
      const selected=adminSelect.value;
      adminData=data;adminSelect.replaceChildren();
      document.getElementById("admin-privacy-link").hidden=data.privacy_published!==true;
      for(const row of data.campaigns){
        const opt=adminElement("option",row.title+"（"+row.campaign_id+"）");opt.value=row.campaign_id;adminSelect.append(opt);
      }
      if(!data.campaigns.length){const opt=adminElement("option","キャンペーンなし");opt.value="";adminSelect.append(opt);}
      else adminSelect.value=data.campaigns.some(x=>x.campaign_id===selected)?selected:
        (data.campaigns.find(x=>x.accepting)||data.campaigns.at(-1)).campaign_id;
      adminUpdated.textContent="更新："+adminDate(data.as_of);renderAdmin();
    }catch(error){if(seq===adminLoad){adminUpdated.textContent=error.message==="library_http_401"?"セッション期限切れ。再ログインが必要です。":"取得失敗（表示済みデータは前回取得時点）";if(!adminData)renderAdmin();}}
    finally{if(seq===adminLoad)adminRefresh.disabled=false;}
  }
  const navIcons={home:"home",operations:"search",campaign:"gift",entries:"file",shipping:"box",mail:"bell",privacy:"scale",settings:"settings",logs:"clock"};
  document.querySelectorAll("#admin-nav [data-admin],#mobile-nav [data-admin]").forEach(b=>{
    b.prepend(adminIcon(navIcons[b.dataset.admin]));b.addEventListener("click",()=>{if(!b.closest("#mobile-nav")&&aiOpen&&b.dataset.admin==="operations")setAiOpen(false);adminNavigate(b.dataset.admin);});
  });
  document.getElementById("nav-toggle").addEventListener("click",()=>{const open=document.documentElement.classList.toggle("nav-open");document.getElementById("nav-toggle").setAttribute("aria-expanded",String(open));});
  const searchBox=document.getElementById("admin-search-box"),searchInput=document.getElementById("admin-search-input"),searchResults=document.getElementById("admin-search-results");
  let searchGeneration=0;
  async function dashboardSearch(){
    const generation=++searchGeneration,query=searchInput.value.trim().toLocaleLowerCase();
    searchResults.replaceChildren();if(!query)return;
    try{
      const schema=await loadDashboardSchema();
      if(generation!==searchGeneration)return;
      for(const action of schema.actions.filter(a=>(a.name+" "+a.id).toLocaleLowerCase().includes(query))){
        adminButton(searchResults,action.name,()=>{searchBox.hidden=true;openDashboardAction(action.id);});
      }
      const row=adminCampaign();
      if(row&&!row.purged){
        const result=await libraryRequest("/campaigns",{action:"entries",campaign_id:row.campaign_id});
        if(generation!==searchGeneration)return;
        for(const entry of (result.entries||[]).filter(e=>[e.applicant_id,e.tumblr_blog,e.telegram_username].some(v=>typeof v==="string"&&v.toLocaleLowerCase().includes(query)))){
          adminButton(searchResults,"応募者："+entry.applicant_id,()=>{searchBox.hidden=true;entrySearch=entry.applicant_id;adminNavigate("entries");});
        }
      }
      if(!searchResults.children.length)searchResults.append(adminElement("p","一致する操作・応募者はありません。"));
    }catch(error){if(generation===searchGeneration)searchResults.append(adminElement("p","検索対象を取得できません。"));}
  }
  document.getElementById("header-search").addEventListener("click",()=>{if(aiOpen)setAiOpen(false);searchBox.hidden=!searchBox.hidden;if(!searchBox.hidden)searchInput.focus();});
  searchInput.addEventListener("change",dashboardSearch);
  searchInput.addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();dashboardSearch();}});
  document.getElementById("mobile-draw").prepend(adminIcon("target"));
  document.getElementById("mobile-draw").addEventListener("click",()=>adminAsk("抽選を実行",true));
  adminRefresh.addEventListener("click",refreshAdmin);
  adminSelect.addEventListener("change",renderAdmin);
  // A single owner workspace, with independent data loading.
  loadDashboardSchema().catch(()=>{feedback.textContent="操作一覧を取得できません。";});
  refreshAdmin();
  offerSnapshotRestore();
  offerPlanRestore();
})();
