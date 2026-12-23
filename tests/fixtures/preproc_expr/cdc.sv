// The compile without defines takes the unsynchronized reader.
module top(input logic ca, input logic cb, input logic d, output logic q);
  logic s;
  always_ff @(posedge ca) s <= d;
`ifdef (SYNC && !BYPASS)
  logic m;
  always_ff @(posedge cb) begin m <= s; q <= m; end
`else
  always_ff @(posedge cb) q <= s;
`endif
endmodule
