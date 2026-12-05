const ViewYardScreen = {
  props: ["canWrite"],
  data() {
    return {
      rows: [],
      mass: [],
      err: "",
      msg: "",
      promoteForm: { pick_id: null, mass_code: "" },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const [y, m] = await Promise.all([CorkApi.yardMass(), CorkApi.massBatches()]);
        this.rows = y.items || [];
        this.mass = m.items || [];
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    async promote(pickId) {
      if (!this.canWrite) return;
      const massCode = `MB-${Date.now()}`;
      try {
        await CorkApi.massPromote({ pick_id: pickId, mass_code: massCode });
        this.msg = "量产合格灯已亮";
        await this.load();
      } catch (e) {
        // 未闭环 / 锁争用都在此显式打红，绝不静默亮绿灯
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>成品仓大屏 · 量产合格口径</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">
        绿灯只认真实物化的量产合格行（与试检闭环回执共提交）；仍在试检的批次一律红灯/不可售，页面徽标不能改判。
      </p>
      <div class="stat"><span>可售合格批</span>
        <strong style="color:#1f6b5c">{{ rows.filter(r => r.saleable).length }}</strong>
      </div>
      <div class="stat"><span>试检中（不可售）</span>
        <strong style="color:#a33">{{ rows.filter(r => !r.saleable).length }}</strong>
      </div>
    </div>
    <div class="panel">
      <h2>库页亮灯台账</h2>
      <table class="data">
        <thead>
          <tr><th>试检单</th><th>试验批</th><th>冲坯批</th><th>闭环回执</th><th>量产批号</th><th>状态灯</th><th>可售</th><th></th></tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.pick_id">
            <td>{{r.pick_code}}</td>
            <td>{{r.trial_batch}}</td>
            <td>{{r.batch_code}}</td>
            <td>{{r.closure_code || '—'}}</td>
            <td>{{r.mass_code || '—'}}</td>
            <td>
              <span v-if="r.mass_qualified" class="lamp lamp-green">量产合格</span>
              <span v-else-if="r.trial_closed" class="lamp lamp-amber">已闭环待晋升</span>
              <span v-else class="lamp lamp-red">试检中</span>
            </td>
            <td>
              <span v-if="r.saleable" class="badge mass-green">可售</span>
              <span v-else class="badge no-sale">不可售</span>
            </td>
            <td>
              <button v-if="r.trial_closed && !r.mass_qualified"
                      class="btn ghost" :disabled="!canWrite"
                      @click="promote(r.pick_id)">亮量产灯</button>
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
