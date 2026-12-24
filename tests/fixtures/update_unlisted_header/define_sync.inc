`define SYNC(D, Q) logic s; always_ff @(posedge cb) begin s <= D; Q <= s; end
