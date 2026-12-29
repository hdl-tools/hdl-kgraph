// #819: a clock mux whose select set_case_analysis ties passes the clock it picks.
module top(input clk, input scan_clk, input scan_mode, input other_sel, input d,
           output reg q2, output qa, output qb);
  wire clk_n = ~clk;
  wire gclk  = scan_mode ? scan_clk : clk_n;
  reg q1;
  always @(posedge clk)  q1 <= d;
  always @(posedge gclk) q2 <= q1;
  // The same mux module: its select is tied in u_a only.
  cmux u_a (.c0(clk), .c1(scan_clk), .sel(scan_mode), .d(q1), .q(qa));
  cmux u_b (.c0(clk), .c1(scan_clk), .sel(other_sel), .d(q1), .q(qb));
endmodule

module cmux(input c0, input c1, input sel, input d, output reg q);
  wire co;
  assign co = sel ? c1 : c0;
  always @(posedge co) q <= d;
endmodule
