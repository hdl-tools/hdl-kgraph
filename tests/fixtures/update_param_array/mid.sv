// The width of an element's port is a parameter of this module: with K = 2 the
// eight bits of a_q are split over the four elements.
module mid #(parameter K = 1) (input logic ca, cb, input logic [7:0] d, output logic [7:0] q);
  logic [7:0] a_q;
  always_ff @(posedge ca) a_q <= d;
  sync #(.W(K)) u [3:0] (.cb(cb), .d(a_q), .q(q));
endmodule
