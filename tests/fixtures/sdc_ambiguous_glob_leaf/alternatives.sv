// #477: alternatives of one instance: an if-generate and an `ifdef.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top #(parameter P = 0) (input logic ca, cb, cc, cd, input logic [1:0] d, output logic [1:0] q);
  if (P) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  end else begin : g
    leaf u (.ca(cc), .cb(cd), .d(d[0]), .q(q[0]));
  end
`ifdef FOO
  leaf w (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
`else
  leaf w (.ca(cc), .cb(cd), .d(d[1]), .q(q[1]));
`endif
endmodule
