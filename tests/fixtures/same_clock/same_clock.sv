// [cdc] same_clock (#248): a clock passed through a 2:1 clock mux is kept as
// a domain of its own, so the registers on either side of the mux cross
// clk_i <-> core_clk. Declaring the two one clock hides those crossings (and
// the reset launched in clk_i that resets core_clk flops); the crossings to
// the third, undeclared clock (aux_clk_i) stay reported.

module clk_mux2 (
    input  logic clk0_i,
    input  logic clk1_i,
    input  logic sel_i,
    output logic clk_o
);
  assign clk_o = sel_i ? clk1_i : clk0_i;
endmodule

module same_clock_top (
    input  logic       clk_i,
    input  logic       scan_clk_i,
    input  logic       scan_mode_i,
    input  logic       aux_clk_i,
    input  logic       rst_ni,
    input  logic [7:0] d_i,
    output logic [7:0] q_o,
    output logic [7:0] aux_o
);
  logic core_clk;

  clk_mux2 u_mux (
      .clk0_i(clk_i),
      .clk1_i(scan_clk_i),
      .sel_i (scan_mode_i),
      .clk_o (core_clk)
  );

  logic [7:0] in_q, core_q;
  logic       core_rst_n;

  // Launched in clk_i.
  always_ff @(posedge clk_i or negedge rst_ni)
    if (!rst_ni) in_q <= '0;
    else in_q <= d_i;

  // A reset launched by a clk_i register.
  always_ff @(posedge clk_i or negedge rst_ni)
    if (!rst_ni) core_rst_n <= 1'b0;
    else core_rst_n <= 1'b1;

  // clk_i -> core_clk, and a clk_i reset on core_clk flops.
  always_ff @(posedge core_clk or negedge core_rst_n)
    if (!core_rst_n) core_q <= '0;
    else core_q <= in_q;

  // core_clk -> clk_i.
  always_ff @(posedge clk_i) q_o <= core_q;

  // clk_i -> aux_clk_i and core_clk -> aux_clk_i: a third clock, undeclared.
  always_ff @(posedge aux_clk_i) aux_o <= in_q ^ core_q;
endmodule
