// #193: a 2-flop shift-register synchronizer with a simulation-only delay
// model behind an `ifdef (modelled on a real SoC's cdc_sync). With no defines, both-branches
// mode keeps both branches: the `else branch is a recognized n_flop, and the
// model adds two more crossings of the same input — a single-flop capture
// (d_prev_q) and a mux in front of the first stage (stage0_d). Those exist only
// in the alternative branch and must not count as unsynchronized. The macro
// name is deliberately not SIMULATION: the evidence is the branch, not a name.
module br_sync (
    input  logic clk_i,
    input  logic d_i,
    output logic q_o
);
  logic [1:0] sync_q;
`ifdef CDC_DELAY_MODEL
  logic stage0_d;
  logic d_prev_q;
  always_ff @(posedge clk_i) d_prev_q <= d_i;
  always_comb begin
    stage0_d = d_i;
    if (d_i !== d_prev_q) stage0_d = sync_q[0];
  end
`endif
  always_ff @(posedge clk_i) begin
`ifdef CDC_DELAY_MODEL
    sync_q[0] <= stage0_d;
`else
    sync_q[0] <= d_i;
`endif
    sync_q[1] <= sync_q[0];
  end
  assign q_o = sync_q[1];
endmodule

module br_top (
    input  logic clk_a,
    input  logic clk_b,
    input  logic d,
    output logic q,
    output logic raw_q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  br_sync u_sync (.clk_i(clk_b), .d_i(a_q), .q_o(q));
  // An ordinary unsynchronized crossing next to it: still counted.
  always_ff @(posedge clk_b) raw_q <= a_q;
endmodule
