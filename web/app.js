Vue.createApp({
  data: () => ({
    thread:null, busy:false, history:[], question:"", selected:-1, progress:"",
    examples:[
      ["跨月预算","2026-09-30 北京 专员 3天 预算"],
      ["查询限额","2026-09-30 专员去北京，住宿每天能报多少？"],
      ["费用核对","2026-10-01 北京 专员 住宿费花了395.80元，超标吗？"],
      ["多轮追问","那交通呢？"]
    ]
  }),
  computed:{
    current(){return this.history[this.selected]?.r},
    lines(){
      const r=this.current;
      if(!r?.verified) return [];
      return r.trip.lines || (r.evidence.citation?[r.evidence]:[]);
    },
    routing(){return {rules:"规则路由",ollama:"Ollama 选工具",deepseek:"DeepSeek 选工具","rule-fallback":"模型路由回退"}[this.current.routing]}
  },
  mounted(){this.ask(this.examples[0][1])},
  methods:{
    submitKey(e){if(!e.isComposing){e.preventDefault();this.ask(this.question)}},
    clear(){this.history=[];this.thread=null;this.selected=-1;this.question=""},
    scroll(){this.$nextTick(()=>{this.$refs.feed.scrollTop=this.$refs.feed.scrollHeight})},
    async ask(text){
      if(this.busy||!text.trim())return;
      const body={question:text.trim()};
      if(this.thread)body.thread_id=this.thread;
      this.busy=true;
      this.question="";
      this.progress="正在查询";
      this.selected=-1;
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
              this.thread=v.thread_id;
              this.selected=this.history.length-1;
            }
          }
        }
        if(!row.r)throw new Error("连接中断，请重新查询。");
      }catch(e){row.error="查询未完成，请检查本地服务后重试。";this.question=text}
      finally{this.busy=false;this.scroll()}
    }
  }
}).mount("#app");
