// #193: one more top around the SoC of cdc_multi_top.sv.
module mt_top_c (
    input  logic pll_clk,
    input  logic ref_clk,
    input  logic d,
    output logic q
);
  mt_soc u_soc (.core_clk_i(pll_clk), .cpu_clk_i(ref_clk), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule
