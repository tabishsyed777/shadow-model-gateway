function safeText(v){const el=document.createElement('span');el.textContent=v;return el.innerHTML}

async function copyCode(id,btn){try{await navigator.clipboard.writeText(document.getElementById(id).firstChild.textContent.trim());btn.textContent='Copied'}catch{btn.textContent='Select text to copy'}}

    
        const pairs=[
          {a:'Refund for order ORD-7712 is delayed. Recommended next step: confirm payment processor settlement status and reply with an updated ETA.',b:'Order ORD-7712 has an open delayed-refund ticket. Verify settlement in ledger, check duplicate charge protection, and notify the customer with a firm timeline.',ma:'cand-small',mb:'prod-large'},
          {a:'Detected potential PII (email + ACME key). Redacted before storage; proposed tool call logged as observation only.',b:'Redaction complete. No external side effects allowed in shadow path. High confidence for summarization task.',ma:'prod-large',mb:'cand-small'}
        ];
        let idx=0, on=true;
        function vote(c){const p=pairs[idx];document.getElementById('vote-msg').textContent=c==='TIE'?`Recorded TIE. Unmasked: A=${p.ma}, B=${p.mb}`:`Preferred ${c} (${c==='A'?p.ma:p.mb})`;}
        function nextPair(){idx=(idx+1)%pairs.length;document.getElementById('resp-a').textContent=pairs[idx].a;document.getElementById('resp-b').textContent=pairs[idx].b;document.getElementById('vote-msg').textContent='';}
        function calcCost(){
          const r=+document.getElementById('req-slider').value, s=+document.getElementById('rate-slider').value/100;
          document.getElementById('req-label').textContent=r.toLocaleString();
          document.getElementById('rate-label').textContent=Math.round(s*100)+'%';
          const prod=r*((500/1e6)*3+(256/1e6)*15), cand=r*((500/1e6)*0.3+(256/1e6)*1.5);
          document.getElementById('cost-prod').textContent='$'+prod.toFixed(2);
          document.getElementById('cost-cand').textContent='$'+cand.toFixed(2);
          document.getElementById('cost-shadow').textContent='$'+(cand*(on?s:0)).toFixed(2);
          document.getElementById('cost-save').textContent=`$${(prod-cand).toFixed(2)} (90%)`;
        }
        function toggleKill(){on=!on;const b=document.getElementById('kill-btn');b.textContent=on?'Enabled':'Paused';b.className=on?'btn btn-sm btn-primary':'btn btn-sm';calcCost();}
        calcCost();
        
  