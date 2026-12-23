// #419: three.sv with its blocks named g1 (loop), g2 and g3.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, input logic [3:0] d, s, output logic [3:0] q);
  for (genvar i = 0; i < 2; i++) begin : g1
    cleaf u (.ca(ca), .cb(cb), .d(d[i]), .s(s[i]), .q(q[i]));
  end
  if (1) begin : g2
    cleaf u (.ca(ca), .cb(cb), .d(d[2]), .s(s[2]), .q(q[2]));
  end
  if (1) begin : g3
    cleaf u (.ca(ca), .cb(cb), .d(d[3]), .s(s[3]), .q(q[3]));
  end
endmodule
