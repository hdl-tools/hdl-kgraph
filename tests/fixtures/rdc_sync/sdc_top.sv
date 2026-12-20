// #238: SDC exceptions on reset-domain crossings (sdc_top.sdc). Each pair
// of clocks has one asynchronous reset launched in the first and resetting
// a flop of the second.
module sd_cross (input logic clk_l, clk_r, req, d, output logic q);
  logic soft_rst_q;
  always_ff @(posedge clk_l) soft_rst_q <= req;
  always_ff @(posedge clk_r or negedge soft_rst_q)
    if (!soft_rst_q) q <= 1'b0; else q <= d;
endmodule

module sd_top (input logic clk_a, clk_b, clk_c, clk_d, clk_e, clk_f, req, d,
               output logic [4:0] q);
  sd_cross u_grp (.clk_l(clk_a), .clk_r(clk_b), .req(req), .d(d), .q(q[0]));  // clock groups
  sd_cross u_fp  (.clk_l(clk_c), .clk_r(clk_d), .req(req), .d(d), .q(q[1]));  // false path c -> d
  sd_cross u_rev (.clk_l(clk_d), .clk_r(clk_c), .req(req), .d(d), .q(q[2]));  // not d -> c
  sd_cross u_ex  (.clk_l(clk_e), .clk_r(clk_f), .req(req), .d(d), .q(q[3]));  // exclusive
  sd_cross u_raw (.clk_l(clk_a), .clk_r(clk_c), .req(req), .d(d), .q(q[4]));  // reported
endmodule
