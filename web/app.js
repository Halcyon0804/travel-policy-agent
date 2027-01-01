const money = n => Number(n).toLocaleString("zh-CN", {maximumFractionDigits:2});
const shortDate = day => day.slice(5).replace("-", "/");
const titleOf = r => r.slots.city + (r.trip.options ? "差旅预算" : r.slots.fee + (r.slots.expense ? "费核对" : "限额"));

Vue.createApp({
  data: () => ({
    cloud:location.pathname.startsWith('/travel/'), thread:null, busy:false, history:[], question:"", selected:-1, progress:"",
    option:0, copyStatus:"",
    examples:[
      ["跨月预算","2026-09-30 去北京出差 3 天，专员预算多少？"],
      ["查询限额","2026-09-30 专员去北京，住宿每天能报多少？"],
      ["费用核对","2026-10-01 北京专员住宿费花了 395.80 元，超标吗？"],
      ["追问交通","那交通呢？"]
    ]
  }),
  computed:{
    current(){return this.history[this.selected]?.r},
    plan(){return this.current?.trip.options?.[this.option]},
    days(){
      const groups=new Map();
      for(const line of this.current?.trip.lines || []){
        if(!groups.has(line.day)) groups.set(line.day,{date:line.day,lines:[],transit:0,lodging:null});
        const day=groups.get(line.day);
        day.lines.push(line);
        if(line.fee==="住宿") day.lodging=this.option ? Math.floor(line.amount*4/5) : line.amount;
        else day.transit=line.amount;
      }
      return Array.from(groups.values());
    },
    period(){
      const start=this.current.slots.day, last=this.days.at(-1)?.date;
      return start + (last && last!==start ? " 至 " + last : "");
    }
  },
  mounted(){if(!this.cloud)this.ask(this.examples[0][1])},
  methods:{
    money,shortDate,titleOf,
    adjustment(trip){
      const first=trip.lines.find(line=>line.fee==="住宿");
      if(!first) return "";
      const next=trip.lines.find(line=>line.fee===first.fee && line.amount!==first.amount);
      if(!next) return "";
      const [,month,day]=next.day.split("-").map(Number);
      return month+" 月 "+day+" 日起，"+first.fee+"限额从 "+first.amount+" 元调至 "+next.amount+" 元。";
    },
    printSheet(){window.print()},
    routing(r){return {rules:"规则路由",ollama:"Ollama 选工具",deepseek:"DeepSeek 选工具","rule-fallback":"模型路由回退"}[r.routing]},
    select(i,jump=false){
      this.selected=i;
      this.option=0;
      this.copyStatus="";
      this.$nextTick(()=>{
        this.$refs.sheet.scrollTop=0;
        if(jump) this.$refs.sheet.focus();
      });
    },
    async copySheet(){
      const r=this.current;
      const text=[titleOf(r)+" · "+r.slots.role+" · "+this.period];
      if(this.plan){
        text.push(this.plan.name+" ¥"+this.plan.total,"日期\t住宿\t市内交通\t小计（元）");
        for(const d of this.days) text.push([d.date,d.lodging??"—",d.transit,d.lodging+d.transit].join("\t"));
        text.push(this.$refs.note.innerText);
      }else text.push(r.answer);
      text.push("示例制度，金额仅供演示");
      try{
        await navigator.clipboard.writeText(text.join("\n"));
        this.copyStatus="已复制";
      }catch{this.copyStatus="请手动复制"}
      clearTimeout(this.copyTimeout);
      this.copyTimeout=setTimeout(()=>this.copyStatus="",2200);
    },
    submitKey(e){if(!e.isComposing){e.preventDefault();this.ask(this.question)}},
    clear(){this.history=[];this.thread=null;this.select(-1);this.question="";this.$refs.input.focus()},
    scroll(){this.$nextTick(()=>{this.$refs.feed.scrollTop=this.$refs.feed.scrollHeight})},
    async askModel(message){
      const history=this.history.filter(turn=>turn.r).slice(-4)
        .map(turn=>({q:turn.q,a:turn.r.answer.slice(0,400)}))
      this.busy=true
      this.question=""
      this.progress="正在理解问题并核对制度"
      this.history.push({q:message})
      const row=this.history.at(-1)
      this.scroll()
      try{
        const res=await fetch('/api/travel',{
          method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({message,history,state:this.thread}),signal:AbortSignal.timeout(38500)
        })
        if(res.status===429)throw new RangeError()
        if(!res.ok)throw new Error()
        const result=await res.json()
        if(result.engine!=='llm'||!result.answer)throw new Error()
        this.thread=result.state
        row.r=result
        this.select(this.history.length-1)
      }catch(e){
        row.error=e instanceof RangeError?'当前请求过多或模型额度不足，请稍后再试。':'模型暂时不可用，请稍后重试。'
        this.question=message
      }finally{this.busy=false;this.scroll()}
    },
    async ask(text){
      if(this.busy||!text.trim())return;
      if(this.cloud)return this.askModel(text.trim())
      const body={question:text.trim()};
      if(this.thread)body.thread_id=this.thread;
      this.busy=true;
      this.question="";
      this.progress="正在查询";
      this.select(-1);
      this.history.push({q:body.question});
      const row=this.history.at(-1);
      this.scroll();
      try{
        const res=await fetch("/api/chat/stream",{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify(body),signal:AbortSignal.timeout(95000)});
        if(!res.ok)throw new Error("服务暂不可用，请重试。");
        const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer="";
        while(true){
          const {done,value}=await reader.read();
          if(done)break;
          buffer+=value;
          const packets=buffer.split("\n\n");
          buffer=packets.pop();
          for(const packet of packets){
            const [event,data]=packet.split("\n");
            const v=JSON.parse(data.slice(6));
            if(event==="event: step")this.progress=v.label;
            if(event==="event: error")throw new Error(v.message);
            if(event==="event: result"){
              row.r=v;
              if(v.trip.options) row.adjustment=this.adjustment(v.trip);
              this.thread=v.thread_id;
              this.select(this.history.length-1);
            }
          }
        }
        if(!row.r)throw new Error("连接中断，请重新查询。");
      }catch(e){row.error="查询未完成，请检查本地服务后重试。";this.question=text}
      finally{this.busy=false;this.scroll()}
    }
  }
}).mount("#app");
