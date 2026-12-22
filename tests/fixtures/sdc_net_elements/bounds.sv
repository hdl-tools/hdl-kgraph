// #387: element nets the analysis cannot tell apart stay undecided:
//   u_big[64:0]  an array past the element cap (64): not split
//   w_arr[1:0]   split, but every element's d is the one net a_top
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module cap(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule
module top(input logic ca, cb, input logic [64:0] d, output logic [64:0] q,
           output logic [1:0] w);
  logic a_top;
  always_ff @(posedge ca) a_top <= d[0];
  leaf u_big [64:0] (.ca(ca), .cb(cb), .d(d), .q(q));
  cap w_arr [1:0] (.cb(cb), .d(a_top), .q(w));
endmodule
