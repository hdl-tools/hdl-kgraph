// #403: case.sv's leaf as an instance array u[2:0] and in a generate loop
// gl[i].v (#387, #388): u[1]/sel_reg/Q names that element alone,
// gl[1].v/sel_reg/Q that iteration alone.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, input logic [2:0] d, s, input logic [1:0] ld, ls,
           output logic [2:0] q, output logic [1:0] lq);
  cleaf u [2:0] (.ca(ca), .cb(cb), .d(d), .s(s), .q(q));
  for (genvar i = 0; i < 2; i++) begin : gl
    cleaf v (.ca(ca), .cb(cb), .d(ld[i]), .s(ls[i]), .q(lq[i]));
  end
endmodule
