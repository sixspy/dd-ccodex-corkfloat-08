const ViewTrialDesk = {
  props: ["canWrite"],
  data() {
    return {
      picks: [],
      err: "",
      msg: "",
      td: {
        pick_code: "",
        blank_id: null,
        target_mm: 24,
        measured_mm: 24.03,
        ovality_pct: 0.4,
        trial_batch: "",
      },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const p = await CorkApi.picks();
        this.picks = (p.items || []).filter((x) => x.is_trial);
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    async openTrial() {
      if (!this.canWrite) return;
      try {
        await CorkApi.trialOpen(this.td);
        this.msg = "试检批已开（未闭环，不得亮量产灯）";
        this.td.pick_code = "";
        this.td.trial_batch = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async closeTrial(id) {
      if (!this.canWrite) return;
      try {
        await CorkApi.trialClose(id, "合格");
        this.msg = "试检已闭环，回执已写入";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async promote(id) {
      if (!this.canWrite) return;
      const massCode = `MB-${Date.now()}`;
      try {
        await CorkApi.massPromote({ pick_id: id, mass_code: massCode });
        this.msg = "量产合格灯已亮（回执与合格行共提交）";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>孔径试检</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">
        试检批默认未闭环；闭环回执缺失时，量产合格行整笔不出现，库页不亮绿灯。
      </p>
      <div class="form-row"><label>试检单号</label><input v-model="td.pick_code" :disabled="!canWrite" placeholder="AP-...." /></div>
      <div class="form-row"><label>冲坯 id</label><input type="number" v-model.number="td.blank_id" :disabled="!canWrite" /></div>
      <div class="form-row"><label>试验批号</label><input v-model="td.trial_batch" :disabled="!canWrite" placeholder="TR-...." /></div>
      <div class="form-row"><label>目标孔径 mm</label><input type="number" step="0.01" v-model.number="td.target_mm" :disabled="!canWrite" /></div>
      <div class="form-row"><label>实测 mm</label><input type="number" step="0.01" v-model.number="td.measured_mm" :disabled="!canWrite" /></div>
      <div class="form-row"><label>椭圆度 %</label><input type="number" step="0.1" v-model.number="td.ovality_pct" :disabled="!canWrite" /></div>
      <button class="btn" :disabled="!canWrite" @click="openTrial">开试检批</button>
    </div>
    <div class="panel">
      <h2>试检台账</h2>
      <table class="data">
        <thead><tr><th>试检单</th><th>试验批</th><th>冲坯</th><th>等级</th><th>闭环</th><th>量产</th><th></th></tr></thead>
        <tbody>
          <tr v-for="p in picks" :key="p.id">
            <td>{{p.pick_code}}</td><td>{{p.trial_batch}}</td><td>{{p.blank_id}}</td><td>{{p.grade}}</td>
            <td>
              <span v-if="p.trial_closed" class="badge">已闭环</span>
              <span v-else class="badge trial-open">试检中</span>
            </td>
            <td>
              <span v-if="p.mass_code" class="badge mass-green">量产合格</span>
              <span v-else class="badge">未量产</span>
            </td>
            <td>
              <button v-if="!p.trial_closed" class="btn ghost" :disabled="!canWrite" @click="closeTrial(p.id)">闭环</button>
              <button v-else-if="!p.mass_code" class="btn" :disabled="!canWrite" @click="promote(p.id)">亮量产灯</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
