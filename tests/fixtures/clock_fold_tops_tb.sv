// #210: a second testbench of clock_fold_tops.sv's cf_soc, in its own file,
// so an update can add or drop one copy of each clock.
module cf_tb_b (
    input  logic sys_clk,
    input  logic io_clk_i,
    input  logic d,
    output logic q
);
  cf_soc u_soc (.sys_clk_i(sys_clk), .io_clk_i(io_clk_i), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule
