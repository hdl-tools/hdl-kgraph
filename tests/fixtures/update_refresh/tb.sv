module tb_cdc;
  logic clk_a, clk_b, pre, rst_n, d, q;
  cdc_dut u_dut(.clk_a(clk_a), .clk_b(clk_b), .pre(pre), .rst_n(rst_n), .d(d), .q(q));
  always @(posedge clk_a) d <= ~d;
endmodule
