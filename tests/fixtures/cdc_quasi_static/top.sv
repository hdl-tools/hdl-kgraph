// #827: a configuration register that is stable while the other clock reads it.
module top(input clka, input clkb, input [1:0] wdata, input we, input da,
           output reg qb, output reg qm, output reg qs);
  reg mode_a;                                   // configuration register, clka
  always @(posedge clka) if (we) mode_a <= wdata[0];
  reg da_q;
  always @(posedge clka) da_q <= da;
  wire sel_d = mode_a ? da_q : 1'b0;            // mode selects a clka signal or a constant
  always @(posedge clkb) qb <= sel_d;           // through logic: stays a crossing
  always @(posedge clkb) qm <= mode_a;          // the register itself: quasi-static
  reg s1;                                       // a synchronized read stays synchronized
  always @(posedge clkb) begin s1 <= mode_a; qs <= s1; end
endmodule
