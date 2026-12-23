// #440: what the skipped branches instantiate, with leaf's ports.
module fast_leaf(input logic ca, cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule
