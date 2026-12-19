// #196: one more top around the SoC of cdc_reuse.sv: more occurrences, no new
// clock pairs or listed paths.
module rp_top_c (
    input  logic pll_clk,
    input  logic ref_clk,
    input  logic aux_clk,
    input  logic d,
    output logic q
);
  rp_soc u_soc (.x_clk(pll_clk), .y_clk(ref_clk), .z_clk(aux_clk), .d_i(d), .q_o(q));
endmodule
