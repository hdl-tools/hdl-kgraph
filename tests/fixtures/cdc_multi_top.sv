// #193: one SoC instantiated by several tops. A testbench ties the SoC's two
// clock ports to one clock, which makes the shared formals a harmful merge, so
// the SoC is analysed once per instance path (#180) — and every crossing inside
// it is found once per top. The report must list each crossing once, with the
// tops it occurs under; adding a top (cdc_multi_top_extra.sv) must not add
// entries, only occurrences.
module mt_soc (
    input  logic core_clk_i,
    input  logic cpu_clk_i,
    input  logic en_i,
    input  logic d_i,
    output logic q_o
);
  logic a_q, b_q, g_q;
  logic gclk;
  assign gclk = cpu_clk_i & en_i;
  always_ff @(posedge core_clk_i) a_q <= d_i;
  always_ff @(posedge cpu_clk_i) b_q <= a_q;  // unsynchronized crossing
  always_ff @(posedge gclk) g_q <= b_q;  // a derived clock: its own domain
  assign q_o = g_q;
endmodule

module mt_top_a (
    input  logic clk_x,
    input  logic clk_y,
    input  logic d,
    output logic q
);
  mt_soc u_soc (.core_clk_i(clk_x), .cpu_clk_i(clk_y), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule

module mt_top_b (
    input  logic sys_clk,
    input  logic cpu_clk,
    input  logic d,
    output logic q
);
  mt_soc u_soc (.core_clk_i(sys_clk), .cpu_clk_i(cpu_clk), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule

module mt_tb_tied (
    input  logic clk,
    input  logic d,
    output logic q
);
  mt_soc u_soc (.core_clk_i(clk), .cpu_clk_i(clk), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule
