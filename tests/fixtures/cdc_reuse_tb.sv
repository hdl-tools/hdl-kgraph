// #197: a block-level testbench of the bank in cdc_reuse.sv, on its own clocks.
module rp_tb_bank (
    input  logic clk_w,
    input  logic clk_r,
    input  logic d,
    output logic q
);
  rp_bank u_bank (.a_clk(clk_w), .b_clk(clk_r), .d_i(d), .q_o(q));
endmodule
