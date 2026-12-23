// The macro picks how the crossing is read: the compile without defines takes
// the unsynchronized reader.
`define READER(ck, d, q) \
  `ifdef SYNC \
    logic m; \
    always_ff @(posedge ck) begin m <= d; q <= m; end \
  `else \
    always_ff @(posedge ck) q <= d; \
  `endif
module top(input logic ca, input logic cb, input logic d, output logic q);
  logic s;
  always_ff @(posedge ca) s <= d;
  `READER(cb, s, q)
endmodule
