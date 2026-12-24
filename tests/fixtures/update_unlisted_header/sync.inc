// A two-flop synchronizer for `a_q`.
logic s;
always_ff @(posedge cb) begin
  s <= a_q;
  q <= s;
end
