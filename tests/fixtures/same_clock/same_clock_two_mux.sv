// [cdc] same_clock (#248) per instance path: one clock mux module on two
// clocks is analysed per instance (#180), so `u_mux_a/clk_o` names the copy
// in u_mux_a only, not the one in u_mux_b.

module sc_mux2 (
    input  logic clk0_i,
    input  logic clk1_i,
    input  logic sel_i,
    output logic clk_o
);
  assign clk_o = sel_i ? clk1_i : clk0_i;
endmodule

module same_clock_two_mux (
    input  logic       clk_a_i,
    input  logic       clk_b_i,
    input  logic       test_clk_i,
    input  logic       test_mode_i,
    input  logic [7:0] d_i,
    output logic [7:0] qa_o,
    output logic [7:0] qb_o
);
  logic mux_a_clk, mux_b_clk;

  sc_mux2 u_mux_a (
      .clk0_i(clk_a_i),
      .clk1_i(test_clk_i),
      .sel_i (test_mode_i),
      .clk_o (mux_a_clk)
  );
  sc_mux2 u_mux_b (
      .clk0_i(clk_b_i),
      .clk1_i(test_clk_i),
      .sel_i (test_mode_i),
      .clk_o (mux_b_clk)
  );

  logic [7:0] a_q, b_q;

  always_ff @(posedge clk_a_i) a_q <= d_i;
  always_ff @(posedge mux_a_clk) qa_o <= a_q;  // clk_a_i -> u_mux_a's clock

  always_ff @(posedge clk_b_i) b_q <= d_i;
  always_ff @(posedge mux_b_clk) qb_o <= b_q;  // clk_b_i -> u_mux_b's clock
endmodule
