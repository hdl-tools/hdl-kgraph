// #203: why a crossing is unsynchronized. `irq_o` is an `assign` of two
// registers in front of a 2-flop synchronizer: logic_before_sync (it can
// glitch), naming the assign. Registering it instead gives n_flop. `raw_q` is
// captured by a single flop: no_synchronizer.
module ur_src (
    input  logic clk,
    input  logic i,
    output logic irq_o
);
  logic en, pend;
  always_ff @(posedge clk) begin
    en   <= i;
    pend <= ~i;
  end
  assign irq_o = en & pend;
endmodule

module ur_sync (
    input  logic clk_i,
    input  logic d_i,
    output logic q_o
);
  logic a, b;
  always_ff @(posedge clk_i) begin
    a <= d_i;
    b <= a;
  end
  assign q_o = b;
endmodule

module ur_top (
    input  logic ca,
    input  logic cb,
    input  logic i,
    output logic q,
    output logic q_raw
);
  logic irq, raw_q;
  ur_src u_s (.clk(ca), .i(i), .irq_o(irq));
  ur_sync u_y (.clk_i(cb), .d_i(irq), .q_o(q));
  always_ff @(posedge ca) raw_q <= i;
  always_ff @(posedge cb) q_raw <= raw_q;
endmodule
