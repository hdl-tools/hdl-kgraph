// #391: the array form of plain.sv (#387): u[1]/q is element 1's pin.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule

module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  leaf u [2:0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
